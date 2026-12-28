#include "FM27Smoothing.h"

#include "Camera/CameraTypes.h"
#include "Async/Async.h"
#include "DynamicResolutionState.h"
#include "Engine/Engine.h"
#include "Engine/GameViewportClient.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/WorldSettings.h"
#include "GlobalShader.h"
#include "HAL/FileManager.h"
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
	TEXT("r.FM27.Smoothing"), 1,
	TEXT("1 = edges are smoothed by our own single pass, 0 = by the engine (TSR). Can be changed during a match."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarPictures(TEXT("r.FM27.Smoothing.Pictures"), 32.0f, TEXT("How many pictures a still place is made of."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarMovingPictures(TEXT("r.FM27.Smoothing.MovingPictures"), 4.0f, TEXT("The same for a moving one."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarKeepBox(TEXT("r.FM27.Smoothing.KeepBox"), 2.2f, TEXT("How far the past may differ from its surroundings in a steady place, in standard deviations."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarTightBox(TEXT("r.FM27.Smoothing.TightBox"), 1.0f, TEXT("The same where something has changed."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarNarrow(TEXT("r.FM27.Smoothing.Narrow"), 3.0f, TEXT("Higher = a crisper picture with less smoothing."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarSharpen(TEXT("r.FM27.Smoothing.Sharpen"), 0.3f, TEXT("How much fine detail is raised in the picture that is shown."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarCalm(TEXT("r.FM27.Smoothing.Calm"), 1.0f, TEXT("Higher = thin rails and nets jitter less, scrolling boards smear more."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarCrowdMoves(TEXT("r.FM27.Smoothing.CrowdMoves"), 0.0f, TEXT("Set by the plugin: 0 = the crowd sits, 1 = it jumps. Its movement is not in the velocities."), ECVF_RenderThreadSafe);
static TAutoConsoleVariable<float> CVarStreak(TEXT("r.FM27.Smoothing.Streak"), 5.5f, TEXT("Lower = what is gone disappears sooner, rails and nets jitter more."), ECVF_RenderThreadSafe);

FRDGTextureRef FM27ShadeNow = nullptr;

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
			SHADER_PARAMETER(float, Sharpen)
			SHADER_PARAMETER(float, Calm)
			SHADER_PARAMETER(float, Streak)
			SHADER_PARAMETER(float, CrowdMoves)
			SHADER_PARAMETER(FVector3f, WorldOffset)
			SHADER_PARAMETER(uint32, bCut)
			SHADER_PARAMETER(uint32, Frame)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, EyeExposure)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneColor)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneDepth)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, SceneVelocity)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, PastColor)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D, PastState)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D<float2>, ShadeNow)
			SHADER_PARAMETER_RDG_TEXTURE(Texture2D<float2>, ShadePast)
			SHADER_PARAMETER(uint32, bShadeNow)
			SHADER_PARAMETER(uint32, bShadePast)
			SHADER_PARAMETER_SAMPLER(SamplerState, Bilinear)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D, OutColor)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D, OutState)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D, OutPicture)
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
		TRefCountPtr<IPooledRenderTarget> Color, State, Shade;	// the last one only if somebody took light from the grass
		FIntPoint Size = FIntPoint::ZeroValue;
		float PreExposure = 1.0f;

		virtual const TCHAR* GetDebugName() const override { return SmoothingName; }
		virtual uint64 GetGPUSizeBytes() const override { return static_cast<uint64>(Size.X) * Size.Y * 16; }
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
			const FRDGTextureDesc ColorDesc = FRDGTextureDesc::Create2D(Size, PF_FloatRGBA, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV);
			const FRDGTextureDesc StateDesc = FRDGTextureDesc::Create2D(Size, PF_FloatRGBA, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV);
			FRDGTextureRef Color = GraphBuilder.CreateTexture(ColorDesc, TEXT("FM27.Smoothing.Color"));
			const FRDGTextureDesc PictureDesc = FRDGTextureDesc::Create2D(Size, PF_FloatR11G11B10, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV);
			FRDGTextureRef Picture = GraphBuilder.CreateTexture(PictureDesc, TEXT("FM27.Smoothing.Picture"));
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
			P->ShadeNow = FM27ShadeNow ? FM27ShadeNow : Black;
			P->bShadeNow = FM27ShadeNow ? 1 : 0;
			P->bShadePast = bPast && Past->Shade ? 1 : 0;
			P->ShadePast = P->bShadePast ? GraphBuilder.RegisterExternalTexture(Past->Shade) : Black;
			P->Bilinear = TStaticSamplerState<SF_Bilinear, AM_Clamp, AM_Clamp>::GetRHI();
			P->OutColor = GraphBuilder.CreateUAV(Color);
			P->OutState = GraphBuilder.CreateUAV(State);
			P->OutPicture = GraphBuilder.CreateUAV(Picture);
			P->WorldOffset = FVector3f(-View.ViewMatrices.GetPreViewTranslation());
			P->CrowdMoves = CVarCrowdMoves.GetValueOnRenderThread();
			P->Streak = CVarStreak.GetValueOnRenderThread();
			P->Calm = CVarCalm.GetValueOnRenderThread();
			P->Sharpen = CVarSharpen.GetValueOnRenderThread();

			TShaderMapRef<FFM27SmoothingCS> Shader(GetGlobalShaderMap(View.GetFeatureLevel()));
			FComputeShaderUtils::AddPass(GraphBuilder, RDG_EVENT_NAME("FM27 smoothing %dx%d", Size.X, Size.Y), Shader, P, FComputeShaderUtils::GetGroupCount(Size, 8));

			TRefCountPtr<FPast> Next = new FPast;
			Next->Size = Size;
			Next->PreExposure = Inputs.PreExposure;
			GraphBuilder.QueueTextureExtraction(Color, &Next->Color);
			GraphBuilder.QueueTextureExtraction(State, &Next->State);
			if (FM27ShadeNow)
			{
				GraphBuilder.QueueTextureExtraction(FM27ShadeNow, &Next->Shade);
			}

			FOutputs Outputs;
			Outputs.FullRes = FScreenPassTexture(Picture, Inputs.OutputViewRect);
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

	/** Uncompressed, because packing a PNG takes longer than everything else in the test */
	void SaveBmp(FString Path, int32 Width, int32 Height, const TArray<FColor>& Pixels)
	{
		Async(EAsyncExecution::ThreadPool, [Path = MoveTemp(Path), Width, Height, Pixels]()
		{
			TArray64<uint8> File;
			auto Put = [&File](uint32 Value, int32 Bytes) { File.Append(reinterpret_cast<const uint8*>(&Value), Bytes); };
			const uint32 Data = Width * Height * 4;
			File.Reserve(54 + Data);
			Put(0x4D42, 2); Put(54 + Data, 4); Put(0, 4); Put(54, 4);
			Put(40, 4); Put(Width, 4); Put(static_cast<uint32>(-Height), 4); Put(1, 2); Put(32, 2); Put(0, 4); Put(Data, 4); Put(0, 4); Put(0, 4); Put(0, 4); Put(0, 4);
			File.Append(reinterpret_cast<const uint8*>(Pixels.GetData()), Data);
			FFileHelper::SaveArrayToFile(File, *(Path + TEXT(".part")));
			IFileManager::Get().Move(*Path, *(Path + TEXT(".part")));
		});
	}
	FDelegateHandle Captured;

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
			Captured = UGameViewportClient::OnScreenshotCaptured().AddLambda([](int32 Width, int32 Height, const TArray<FColor>& Pixels)
			{
				SaveBmp(FPaths::ConvertRelativePathToFull(FScreenshotRequest::GetFilename()), Width, Height, Pixels);
			});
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
			UGameViewportClient::OnScreenshotCaptured().Remove(Captured);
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
		FScreenshotRequest::RequestScreenshot(FPaths::Combine(Test.Folder, Shot + TEXT(".bmp")), false, false);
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
	// Only where the picture is drawn in its full size. Not asked from r.ScreenPercentage: 0 there means that the engine picks a size
	const ISceneViewFamilyScreenPercentage* Scale = InViewFamily.GetScreenPercentageInterface();
	if (!Scale || !FMath::IsNearlyEqual(Scale->GetResolutionFractionsUpperBound()[GDynamicPrimaryResolutionFraction], 1.0f, 0.001f)
		|| !FMath::IsNearlyEqual(InViewFamily.SecondaryViewFraction, 1.0f))
	{
		return;
	}
	InViewFamily.SetTemporalUpscalerInterface(new FSmoothing);
}
