#include "FM27Smoothing.h"

#include "Camera/CameraTypes.h"
#include "Engine/Engine.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/WorldSettings.h"
#include "GlobalShader.h"
#include "HAL/IConsoleManager.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "RenderGraphUtils.h"
#include "SceneRenderTargetParameters.h"
#include "SceneView.h"
#include "ScreenPass.h"
#include "ShaderParameterStruct.h"
#include "SystemTextures.h"
#include "TemporalUpscaler.h"
#include "UnrealClient.h"

static TAutoConsoleVariable<int32> CVarFM27Smoothing(
	TEXT("r.FM27.Smoothing"), 0,
	TEXT("1 = edges are smoothed by our own single pass, 0 = by the engine (TSR). Can be changed during a match."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarPictures(TEXT("r.FM27.Smoothing.Pictures"), 24.0f, TEXT("How many pictures a still place is made of."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarMovingPictures(TEXT("r.FM27.Smoothing.MovingPictures"), 10.0f, TEXT("The same for a moving one."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarKeepBox(TEXT("r.FM27.Smoothing.KeepBox"), 2.2f, TEXT("How far the past may differ from its surroundings in a steady place, in standard deviations."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarTightBox(TEXT("r.FM27.Smoothing.TightBox"), 1.0f, TEXT("The same where something has changed."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarNarrow(TEXT("r.FM27.Smoothing.Narrow"), 3.0f, TEXT("Higher = a crisper picture with less smoothing."), ECVF_RenderThreadSafe);

namespace
{
	const TCHAR* SmoothingName = TEXT("FM27Smoothing");

	class FFM27SmoothingCS : public FGlobalShader
	{
	public:
		DECLARE_GLOBAL_SHADER(FFM27SmoothingCS);
		SHADER_USE_PARAMETER_STRUCT(FFM27SmoothingCS, FGlobalShader);

		BEGIN_SHADER_PARAMETER_STRUCT(FParameters, )
			SHADER_PARAMETER_STRUCT_REF(FViewUniformShaderParameters, View)
			SHADER_PARAMETER(FIntPoint, InputMin)
			SHADER_PARAMETER(FIntPoint, InputMax)
			SHADER_PARAMETER(FIntPoint, OutputSize)
			SHADER_PARAMETER(FVector2f, OutputSizeInv)
			SHADER_PARAMETER(FVector2f, Jitter)
			SHADER_PARAMETER(float, HistoryExposure)
			SHADER_PARAMETER(float, OneOverPreExposure)
			SHADER_PARAMETER(float, MaxPictures)
			SHADER_PARAMETER(float, MovingPictures)
			SHADER_PARAMETER(float, KeepBox)
			SHADER_PARAMETER(float, TightBox)
			SHADER_PARAMETER(float, Narrow)
			SHADER_PARAMETER(uint32, bCut)
			SHADER_PARAMETER(uint32, Frame)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, EyeExposure)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneColor)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneDepth)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneVelocity)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, PastColor)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, PastState)
			SHADER_PARAMETER_SAMPLER(SamplerState, Bilinear)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D, OutColor)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D, OutState)
		END_SHADER_PARAMETER_STRUCT()

		static bool ShouldCompilePermutation(const FGlobalShaderPermutationParameters& Parameters)
		{
			return IsFeatureLevelSupported(Parameters.Platform, ERHIFeatureLevel::SM5);
		}
	};
	IMPLEMENT_GLOBAL_SHADER(FFM27SmoothingCS, "/Plugin/FM27LiveBridge/FM27Smoothing.usf", "MainCS", SF_Compute);

	/** What is kept from picture to picture */
	class FPast final : public UE::Renderer::Private::ITemporalUpscaler::IHistory, public FRefCountedObject
	{
	public:
		TRefCountPtr<IPooledRenderTarget> Color, State;
		FIntPoint Size = FIntPoint::ZeroValue;
		float PreExposure = 1.0f;

		virtual const TCHAR* GetDebugName() const override { return SmoothingName; }
		virtual uint64 GetGPUSizeBytes() const override { return static_cast<uint64>(Size.X) * Size.Y * 12; }
		virtual void AddRef() const override { FRefCountedObject::AddRef(); }
		virtual FReturnedRefCountValue Release() const override { return FRefCountedObject::Release(); }
		virtual FReturnedRefCountValue GetRefCount() const override { return FRefCountedObject::GetRefCount(); }
	};

	class FSmoothing final : public UE::Renderer::Private::ITemporalUpscaler
	{
	public:
		virtual const TCHAR* GetDebugName() const override { return SmoothingName; }
		virtual float GetMinUpsampleResolutionFraction() const override { return 1.0f; }
		virtual float GetMaxUpsampleResolutionFraction() const override { return 1.0f; }
		virtual ITemporalUpscaler* Fork_GameThread(const FSceneViewFamily& ViewFamily) const override { return new FSmoothing; }

		virtual FOutputs AddPasses(FRDGBuilder& GraphBuilder, const FSceneView& View, const FInputs& Inputs) const override
		{
			const FIntPoint Size = Inputs.OutputViewRect.Size();
			const FPast* Past = static_cast<const FPast*>(Inputs.PrevHistory.GetReference());
			const bool bPast = Past && Past->Color && Past->State && Past->Size == Size && !View.bCameraCut;
			const FRDGTextureDesc ColorDesc = FRDGTextureDesc::Create2D(Size, PF_FloatR11G11B10, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV);
			const FRDGTextureDesc StateDesc = FRDGTextureDesc::Create2D(Size, PF_FloatRGBA, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV);
			FRDGTextureRef Color = GraphBuilder.CreateTexture(ColorDesc, TEXT("FM27.Smoothing.Color"));
			FRDGTextureRef State = GraphBuilder.CreateTexture(StateDesc, TEXT("FM27.Smoothing.State"));
			FRDGTextureRef Black = GSystemTextures.GetBlackDummy(GraphBuilder);

			FFM27SmoothingCS::FParameters* P = GraphBuilder.AllocParameters<FFM27SmoothingCS::FParameters>();
			P->View = View.ViewUniformBuffer;
			P->InputMin = Inputs.SceneColor.ViewRect.Min;
			P->InputMax = Inputs.SceneColor.ViewRect.Max - FIntPoint(1, 1);
			P->OutputSize = Size;
			P->OutputSizeInv = FVector2f(1.0f / Size.X, 1.0f / Size.Y);
			P->Jitter = Inputs.TemporalJitterPixels;
			P->HistoryExposure = bPast ? Inputs.PreExposure / Past->PreExposure : 1.0f;
			P->OneOverPreExposure = 1.0f / Inputs.PreExposure;
			P->MaxPictures = CVarPictures.GetValueOnRenderThread();
			P->MovingPictures = CVarMovingPictures.GetValueOnRenderThread();
			P->KeepBox = CVarKeepBox.GetValueOnRenderThread();
			P->TightBox = CVarTightBox.GetValueOnRenderThread();
			P->Narrow = CVarNarrow.GetValueOnRenderThread();
			P->bCut = bPast ? 0 : 1;
			P->Frame = View.Family->FrameNumber;
			P->EyeExposure = Inputs.EyeAdaptationTexture;
			P->SceneColor = Inputs.SceneColor.Texture;
			P->SceneDepth = Inputs.SceneDepth.Texture;
			P->SceneVelocity = Inputs.SceneVelocity.Texture;
			P->PastColor = bPast ? GraphBuilder.RegisterExternalTexture(Past->Color) : Black;
			P->PastState = bPast ? GraphBuilder.RegisterExternalTexture(Past->State) : Black;
			P->Bilinear = TStaticSamplerState<SF_Bilinear, AM_Clamp, AM_Clamp>::GetRHI();
			P->OutColor = GraphBuilder.CreateUAV(Color);
			P->OutState = GraphBuilder.CreateUAV(State);

			TShaderMapRef<FFM27SmoothingCS> Shader(GetGlobalShaderMap(View.GetFeatureLevel()));
			FComputeShaderUtils::AddPass(GraphBuilder, RDG_EVENT_NAME("FM27 smoothing %dx%d", Size.X, Size.Y), Shader, P, FComputeShaderUtils::GetGroupCount(Size, 8));

			TRefCountPtr<FPast> Next = new FPast;
			Next->Size = Size;
			Next->PreExposure = Inputs.PreExposure;
			GraphBuilder.QueueTextureExtraction(Color, &Next->Color);
			GraphBuilder.QueueTextureExtraction(State, &Next->State);

			FOutputs Outputs;
			Outputs.FullRes = FScreenPassTexture(Color, Inputs.OutputViewRect);
			Outputs.NewHistory = Next;
			return Outputs;
		}
	};

	// ------------------------------------------------------------------------------------------------------------------------------------------
	// Test: one pan and one still view with each setting, over a paused match, every picture saved. fm27.SmoothTest <folder> <degrees per
	// picture> <settings>;<settings>;... The last one is the measure for the others: it stands still at every place of the pan.
	// ------------------------------------------------------------------------------------------------------------------------------------------
	struct FSmoothTest
	{
		static constexpr int32 Lead = 48, Shots = 8, Still = 40;
		FString Folder;
		float Rate = 0.05f;
		TArray<FString> Settings;
		int32 Which = -1, Step = 0, Place = 0;
		int32 NextWhich = -1, NextStep = -1, NextPlace = 0;		// taken over at the start of the next picture, because the view is asked for twice
		uint64 LastFrame = 0;
	};
	FSmoothTest Test;

	FAutoConsoleCommand SmoothTestCommand(TEXT("fm27.SmoothTest"), TEXT("Pictures for comparing edge smoothing, see FM27Smoothing.cpp"), FConsoleCommandWithArgsDelegate::CreateLambda([](const TArray<FString>& Args)
	{
		if (Args.Num() >= 3 && Test.Which < 0)
		{
			Test = FSmoothTest();
			Test.Folder = Args[0];
			Test.Rate = FCString::Atof(*Args[1]);
			FString Rest = Args[2];
			for (int32 k = 3; k < Args.Num(); ++k)
			{
				Rest += TEXT(" ") + Args[k];
			}
			Rest.ParseIntoArray(Test.Settings, TEXT(";"));
			Test.Which = 0;
		}
	}));
}

void FFM27SmoothingExtension::SetupViewPoint(APlayerController* Player, FMinimalViewInfo& InViewInfo)
{
	if (Test.Which < 0 || !Player || !GEngine)
	{
		return;
	}
	if (Test.LastFrame != GFrameCounter)		// once per picture
	{
		Test.LastFrame = GFrameCounter;
		if (Test.NextStep >= 0)
		{
			Test.Which = Test.NextWhich;
			Test.Step = Test.NextStep;
			Test.Place = Test.NextPlace;
			Test.NextStep = -1;
		}
		if (Test.Which < 0)
		{
			Player->GetWorldSettings()->SetTimeDilation(1.0f);
			FFileHelper::SaveStringToFile(TEXT("done"), *FPaths::Combine(Test.Folder, TEXT("done.txt")));
			return;
		}
		if (Test.Step == 0)
		{
			TArray<FString> Commands;
			Test.Settings[Test.Which].Replace(TEXT("_"), TEXT(" ")).ParseIntoArray(Commands, TEXT("+"));
			for (const FString& Command : Commands)
			{
				GEngine->Exec(Player->GetWorld(), *Command);
			}
			Player->GetWorldSettings()->SetTimeDilation(0.0001f);		// a paused world would not keep its past
		}
		++Test.Step;
	}
	const bool bMeasure = Test.Which == Test.Settings.Num() - 1;
	float Pictures = 0.0f;		// away from the place where the pan ends
	FString Shot;
	const int32 Shown = Test.Step + 1;		// a screenshot shows the picture after the one that asked for it
	if (bMeasure)
	{
		Pictures = static_cast<float>(Test.Place);
		if (Test.Step == FSmoothTest::Still + 24)
		{
			Shot = FString::Printf(TEXT("m%d"), Test.Place);
		}
		else if (Test.Step == FSmoothTest::Still + 26)
		{
			Test.NextPlace = Test.Place + 1;
			Test.NextWhich = Test.NextPlace == FSmoothTest::Shots ? -1 : Test.Which;
			Test.NextStep = 1;
		}
	}
	else if (Test.Step < FSmoothTest::Lead + FSmoothTest::Shots)
	{
		Pictures = static_cast<float>(Test.Step - FSmoothTest::Lead);
		if (Shown >= FSmoothTest::Lead && Shown < FSmoothTest::Lead + FSmoothTest::Shots)
		{
			Shot = FString::Printf(TEXT("%d_pan%d"), Test.Which, Shown - FSmoothTest::Lead);
		}
	}
	else
	{
		const int32 Since = Shown - FSmoothTest::Lead - FSmoothTest::Shots - FSmoothTest::Still;
		if (Since >= 0 && Since < FSmoothTest::Shots)
		{
			Shot = FString::Printf(TEXT("%d_still%d"), Test.Which, Since);
		}
		if (Since == FSmoothTest::Shots + 1)
		{
			Test.NextWhich = Test.Which + 1;
			Test.NextStep = 0;
			Test.NextPlace = 0;
		}
	}
	if (Test.Which == 0 && Test.Step == 1)
	{
		FFileHelper::SaveStringToFile(FString::Printf(TEXT("%.5f %.5f %.6f"), InViewInfo.FOV, InViewInfo.Rotation.Pitch, Test.Rate), *FPaths::Combine(Test.Folder, TEXT("view.txt")));
	}
	InViewInfo.Rotation.Yaw += Pictures * Test.Rate;
	if (!Shot.IsEmpty())
	{
		FScreenshotRequest::RequestScreenshot(FPaths::Combine(Test.Folder, Shot + TEXT(".png")), false, false);
	}
}

void FFM27SmoothingExtension::BeginRenderViewFamily(FSceneViewFamily& InViewFamily)
{
	if (CVarFM27Smoothing.GetValueOnGameThread() == 0 || InViewFamily.GetTemporalUpscalerInterface() || !InViewFamily.EngineShowFlags.AntiAliasing || !InViewFamily.EngineShowFlags.PostProcessing
		|| InViewFamily.Views.Num() != 1 || !InViewFamily.Views[0]->bIsGameView || !InViewFamily.Views[0]->State || InViewFamily.Views[0]->bIsSceneCapture
		|| (InViewFamily.Views[0]->AntiAliasingMethod != AAM_TSR && InViewFamily.Views[0]->AntiAliasingMethod != AAM_TemporalAA))
	{
		return;
	}
	static const IConsoleVariable* ScreenPercentage = IConsoleManager::Get().FindConsoleVariable(TEXT("r.ScreenPercentage"));
	if (ScreenPercentage && ScreenPercentage->GetFloat() > 0.0f && !FMath::IsNearlyEqual(ScreenPercentage->GetFloat(), 100.0f))
	{
		return;
	}
	InViewFamily.SetTemporalUpscalerInterface(new FSmoothing);
}
