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
	/** Each has a bit in every tile. 22 players, officials, ball and posts are 31. */
	constexpr int32 MostThings = 64;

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
			SHADER_PARAMETER(float, Strength)
			SHADER_PARAMETER(FVector3f, CameraOrigin)
			SHADER_PARAMETER(FVector3f, CloudLux)
			SHADER_PARAMETER(FVector3f, ToCloud)
			SHADER_PARAMETER(FUintVector2, ViewMin)
			SHADER_PARAMETER(FUintVector2, ViewMax)
			SHADER_PARAMETER_RDG_BUFFER_SRV(StructuredBuffer<uint>, Tiles)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float4>, SceneColor)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float2>, LightTaken)
		END_SHADER_PARAMETER_STRUCT()

		static bool ShouldCompilePermutation(const FGlobalShaderPermutationParameters& Parameters)
		{
			return IsFeatureLevelSupported(Parameters.Platform, ERHIFeatureLevel::SM5);
		}
		static void ModifyCompilationEnvironment(const FGlobalShaderPermutationParameters& Parameters, FShaderCompilerEnvironment& OutEnvironment)
		{
			OutEnvironment.SetDefine(TEXT("TILE_SIZE"), ShadeTile);
			OutEnvironment.CompilerFlags.Add(CFLAG_AllowTypedUAVLoads);		// the colour is read and written in one step
		}
	};
	IMPLEMENT_GLOBAL_SHADER(FShadeCS, "/Plugin/FM27LiveBridge/FM27PlayerShade.usf", "MainCS", SF_Compute);

	FFM27PlayerShade Shown;		// render thread: what the game thread said last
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
	if (!Color || Shown.Strength <= 0.0f || Shown.Things.IsEmpty())
	{
		return nullptr;
	}
	const FIntRect ViewRect = View.UnscaledViewRect;
	const FIntPoint Size = ViewRect.Size();
	const FIntPoint Grid = FIntPoint::DivideAndRoundUp(Size, ShadeTile);
	const FMatrix WorldToClip = View.ViewMatrices.GetViewProjectionMatrix();
	const FVector ToCamera = View.ViewMatrices.GetPreViewTranslation();
	TArray<uint64> Reached;		// for each tile a bit for each thing
	Reached.SetNumZeroed(Grid.X * Grid.Y);
	TArray<FVector4f> Things, Bars;
	for (const FFM27PlayerShade::FThing& Thing : Shown.Things)
	{
		const FIntRect Part = FM27PartOfPicture(FBox(FVector(Thing.Middle - FVector2D(Thing.Reach), -2.0), FVector(Thing.Middle + FVector2D(Thing.Reach), 7.0)), WorldToClip, Size);
		if (Part.Width() <= 0 || Part.Height() <= 0)
		{
			continue;
		}
		if (Things.Num() >= MostThings)
		{
			break;
		}
		for (int32 Y = Part.Min.Y / ShadeTile; Y * ShadeTile < Part.Max.Y; ++Y)
		{
			for (int32 X = Part.Min.X / ShadeTile; X * ShadeTile < Part.Max.X; ++X)
			{
				Reached[Y * Grid.X + X] |= 1ull << Things.Num();
			}
		}
		Things.Emplace(static_cast<float>(Thing.Middle.X + ToCamera.X), static_cast<float>(Thing.Middle.Y + ToCamera.Y), static_cast<float>((Bars.Num() / 2) * 16 + Thing.Bars), Thing.Reach);
		for (int32 k = Thing.First; k < Thing.First + Thing.Bars; ++k)
		{
			const FFM27PlayerShade::FBar& Bar = Shown.Bars[k];
			Bars.Emplace(FVector3f(Bar.From + ToCamera), Bar.Radius);
			Bars.Emplace(FVector3f(Bar.To + ToCamera), Bar.Alone);
		}
	}
	TArray<uint32> Tiles;
	for (int32 k = 0; k < Reached.Num(); ++k)
	{
		if (Reached[k] != 0)
		{
			Tiles.Append({ static_cast<uint32>(k % Grid.X) | (static_cast<uint32>(k / Grid.X) << 16), static_cast<uint32>(Reached[k]), static_cast<uint32>(Reached[k] >> 32) });
		}
	}
	const int32 TileCount = Tiles.Num() / 3;
	if (TileCount == 0 || TileCount > GRHIMaxDispatchThreadGroupsPerDimension.X)
	{
		return nullptr;
	}
	const FRDGTextureRef Taken = GraphBuilder.CreateTexture(FRDGTextureDesc::Create2D(Size, PF_R8G8, FClearValueBinding::Black, TexCreate_ShaderResource | TexCreate_UAV | TexCreate_RenderTargetable), TEXT("FM27.PlayerShade.LightTaken"));
	AddClearRenderTargetPass(GraphBuilder, Taken);		// nearly free, unlike writing every pixel

	FShadeCS::FParameters* P = GraphBuilder.AllocParameters<FShadeCS::FParameters>();
	P->View = View.ViewUniformBuffer;
	P->SceneTextures = CreateSceneTextureShaderParameters(GraphBuilder, View, ESceneTextureSetupMode::SceneDepth | ESceneTextureSetupMode::GBuffers);	// not the colour, it is written here
	P->Things = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Things"), Things));
	P->Bars = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Bars"), Bars));
	P->Strength = Shown.Strength;
	P->CameraOrigin = FVector3f(-ToCamera);
	P->CloudLux = FVector3f(Shown.CloudLux.R, Shown.CloudLux.G, Shown.CloudLux.B);
	P->ToCloud = Shown.ToCloud;
	P->ViewMin = FUintVector2(ViewRect.Min.X, ViewRect.Min.Y);
	P->ViewMax = FUintVector2(ViewRect.Max.X, ViewRect.Max.Y);
	P->Tiles = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.PlayerShade.Tiles"), Tiles));
	P->SceneColor = GraphBuilder.CreateUAV(Color);
	P->LightTaken = GraphBuilder.CreateUAV(Taken);
	TShaderMapRef<FShadeCS> Shader(GetGlobalShaderMap(View.GetFeatureLevel()));
	FComputeShaderUtils::AddPass(GraphBuilder, RDG_EVENT_NAME("FM27 player shade, %d tiles", TileCount), Shader, P, FIntVector(TileCount, 1, 1));
	return Taken;
}
