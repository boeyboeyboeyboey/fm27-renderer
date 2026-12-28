#include "FM27PlayerShade.h"

#include "FM27Smoothing.h"

#include "GlobalShader.h"
#include "PostProcess/PostProcessInputs.h"
#include "RenderGraphUtils.h"
#include "RenderingThread.h"
#include "SceneRenderTargetParameters.h"
#include "SceneTexturesConfig.h"
#include "SceneView.h"
#include "ShaderCompilerCore.h"
#include "ShaderParameterStruct.h"

namespace FM27PlayerShade	// named: the build puts several files together
{
	constexpr int32 ShadeTile = 16;
	/** cm on the pitch from the middle of a player, beyond it less than 2% of the light is missing */
	constexpr double Reach = 200.0;

	class FShadeCS : public FGlobalShader
	{
	public:
		DECLARE_GLOBAL_SHADER(FShadeCS);
		SHADER_USE_PARAMETER_STRUCT(FShadeCS, FGlobalShader);

		BEGIN_SHADER_PARAMETER_STRUCT(FParameters, )
			SHADER_PARAMETER_STRUCT_REF(FViewUniformShaderParameters, View)
			SHADER_PARAMETER_STRUCT_INCLUDE(FSceneTextureShaderParameters, SceneTextures)
			SHADER_PARAMETER_RDG_BUFFER_SRV(StructuredBuffer<float4>, Things)
			SHADER_PARAMETER_RDG_BUFFER_SRV(StructuredBuffer<float4>, Bars)
			SHADER_PARAMETER(uint32, ThingCount)
			SHADER_PARAMETER(uint32, ThingsNow)
			SHADER_PARAMETER(float, Strength)
			SHADER_PARAMETER(float, StrengthBefore)
			SHADER_PARAMETER(FVector3f, CameraOrigin)
			SHADER_PARAMETER(FVector3f, CloudLux)
			SHADER_PARAMETER(FVector3f, ToCloud)
			SHADER_PARAMETER(FUintVector2, ViewMin)
			SHADER_PARAMETER(FUintVector2, ViewMax)
			SHADER_PARAMETER_RDG_BUFFER_SRV(StructuredBuffer<uint>, Tiles)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float4>, SceneColor)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float>, ShadeChange)
		END_SHADER_PARAMETER_STRUCT()

		static bool ShouldCompilePermutation(const FGlobalShaderPermutationParameters& Parameters)
		{
			return IsFeatureLevelSupported(Parameters.Platform, ERHIFeatureLevel::SM5);
		}
		static void ModifyCompilationEnvironment(const FGlobalShaderPermutationParameters& Parameters, FShaderCompilerEnvironment& OutEnvironment)
		{
			OutEnvironment.SetDefine(TEXT("TILE_SIZE"), ShadeTile);
			OutEnvironment.SetDefine(TEXT("REACH"), static_cast<float>(Reach));
			OutEnvironment.CompilerFlags.Add(CFLAG_AllowTypedUAVLoads);		// the colour is read and written in one step
		}
	};
	IMPLEMENT_GLOBAL_SHADER(FShadeCS, "/Plugin/FM27LiveBridge/FM27PlayerShade.usf", "MainCS", SF_Compute);

	// Render thread: what the game thread said last, and what the last picture was drawn with
	FFM27PlayerShade Shown, Drawn;
}

void FM27SetPlayerShade(FFM27PlayerShade&& What)
{
	ENQUEUE_RENDER_COMMAND(FM27SetPlayerShade)([What = MoveTemp(What)](FRHICommandListImmediate&) mutable
	{
		FM27PlayerShade::Shown = MoveTemp(What);
	});
}

FRDGTextureRef FM27DrawPlayerShade(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessingInputs& Inputs, FRDGTextureRef Color)
{
	using namespace FM27PlayerShade;
	const FFM27PlayerShade Before = MoveTemp(Drawn);
	Drawn = Color && Shown.Strength > 0.0f ? Shown : FFM27PlayerShade();
	if (!Color || (Drawn.Things.IsEmpty() && Before.Things.IsEmpty()))
	{
		return nullptr;
	}
	const FIntRect ViewRect = View.UnscaledViewRect;
	const FIntPoint Size = ViewRect.Size();
	const FIntPoint Grid = FIntPoint::DivideAndRoundUp(Size, ShadeTile);
	const FMatrix WorldToClip = View.ViewMatrices.GetViewProjectionMatrix();
	const FVector ToCamera = View.ViewMatrices.GetPreViewTranslation();
	TBitArray<> Marked(false, Grid.X * Grid.Y);
	TArray<FVector4f> Things, Bars;
	auto Add = [&](const FFM27PlayerShade& What)
	{
		for (const FFM27PlayerShade::FThing& Thing : What.Things)
		{
			const FIntRect Part = FM27PartOfPicture(FBox(FVector(Thing.Middle - FVector2D(Reach), -2.0), FVector(Thing.Middle + FVector2D(Reach), 7.0)), WorldToClip, Size);
			if (Part.Width() <= 0 || Part.Height() <= 0)
			{
				continue;
			}
			for (int32 Y = Part.Min.Y / ShadeTile; Y * ShadeTile < Part.Max.Y; ++Y)
			{
				for (int32 X = Part.Min.X / ShadeTile; X * ShadeTile < Part.Max.X; ++X)
				{
					Marked[Y * Grid.X + X] = true;
				}
			}
			Things.Emplace(static_cast<float>(Thing.Middle.X + ToCamera.X), static_cast<float>(Thing.Middle.Y + ToCamera.Y), static_cast<float>(Bars.Num() / 2), static_cast<float>(Thing.Bars));
			for (int32 k = Thing.First; k < Thing.First + Thing.Bars; ++k)
			{
				const FFM27PlayerShade::FBar& Bar = What.Bars[k];
				Bars.Emplace(FVector3f(Bar.From + ToCamera), Bar.Radius);
				Bars.Emplace(FVector3f(Bar.To + ToCamera), Bar.Alone);
			}
		}
	};
	Add(Drawn);
	const int32 ThingsNow = Things.Num();
	Add(Before);
	TArray<uint32> Tiles;
	for (TConstSetBitIterator<> It(Marked); It; ++It)
	{
		Tiles.Add(static_cast<uint32>(It.GetIndex() % Grid.X) | (static_cast<uint32>(It.GetIndex() / Grid.X) << 16));
	}
	if (Tiles.IsEmpty() || Bars.IsEmpty() || Tiles.Num() > GRHIMaxDispatchThreadGroupsPerDimension.X)
	{
		return nullptr;
	}
	const FRDGTextureRef Change = GraphBuilder.CreateTexture(FRDGTextureDesc::Create2D(Color->Desc.Extent, PF_R16F, FClearValueBinding::White, TexCreate_ShaderResource | TexCreate_UAV), TEXT("FM27.PlayerShade.Change"));
	AddClearUAVPass(GraphBuilder, GraphBuilder.CreateUAV(Change), 1.0f);

	FShadeCS::FParameters* P = GraphBuilder.AllocParameters<FShadeCS::FParameters>();
	P->View = View.ViewUniformBuffer;
	P->SceneTextures = CreateSceneTextureShaderParameters(GraphBuilder, View, ESceneTextureSetupMode::SceneDepth | ESceneTextureSetupMode::GBuffers);	// not the colour, it is written here
	P->Things = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Things"), Things));
	P->Bars = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Bars"), Bars));
	P->ThingCount = Things.Num();
	P->ThingsNow = ThingsNow;
	P->Strength = Drawn.Strength;
	P->StrengthBefore = Before.Strength;
	P->CameraOrigin = FVector3f(-ToCamera);
	const FFM27PlayerShade& Light = Drawn.Things.IsEmpty() ? Before : Drawn;
	P->CloudLux = FVector3f(Light.CloudLux.R, Light.CloudLux.G, Light.CloudLux.B);
	P->ToCloud = Light.ToCloud;
	P->ViewMin = FUintVector2(ViewRect.Min.X, ViewRect.Min.Y);
	P->ViewMax = FUintVector2(ViewRect.Max.X, ViewRect.Max.Y);
	P->Tiles = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Tiles"), Tiles));
	P->SceneColor = GraphBuilder.CreateUAV(Color);
	P->ShadeChange = GraphBuilder.CreateUAV(Change);
	TShaderMapRef<FShadeCS> Shader(GetGlobalShaderMap(View.GetFeatureLevel()));
	FComputeShaderUtils::AddPass(GraphBuilder, RDG_EVENT_NAME("FM27 player shade, %d tiles", Tiles.Num()), Shader, P, FIntVector(Tiles.Num(), FMath::Square(ShadeTile / 8), 1));
	return Change;
}
