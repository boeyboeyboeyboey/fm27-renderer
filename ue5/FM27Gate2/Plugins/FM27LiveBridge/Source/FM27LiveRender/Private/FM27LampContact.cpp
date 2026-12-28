#include "FM27LampContact.h"

#include "FM27Smoothing.h"

#include "GlobalShader.h"
#include "PostProcess/PostProcessInputs.h"
#include "DynamicResolutionState.h"
#include "RenderGraphUtils.h"
#include "RenderingThread.h"
#include "SceneRenderTargetParameters.h"
#include "SceneTexturesConfig.h"
#include "SceneView.h"
#include "ShaderCompilerCore.h"
#include "ShaderParameterStruct.h"

namespace
{
	constexpr int32 TileSize = 16;
	constexpr int32 MaxLamps = 8;

	class FFM27LampContactCS : public FGlobalShader
	{
	public:
		DECLARE_GLOBAL_SHADER(FFM27LampContactCS);
		SHADER_USE_PARAMETER_STRUCT(FFM27LampContactCS, FGlobalShader);

		BEGIN_SHADER_PARAMETER_STRUCT(FParameters, )
			SHADER_PARAMETER_STRUCT_REF(FViewUniformShaderParameters, View)
			SHADER_PARAMETER_STRUCT_INCLUDE(FSceneTextureShaderParameters, SceneTextures)
			SHADER_PARAMETER_ARRAY(FVector4f, LampPlace, [MaxLamps])
			SHADER_PARAMETER_ARRAY(FVector4f, LampToward, [MaxLamps])
			SHADER_PARAMETER_ARRAY(FVector4f, LampPower, [MaxLamps])
			SHADER_PARAMETER(uint32, Lamps)
			SHADER_PARAMETER(float, RayLength)
			SHADER_PARAMETER(float, Gloss)
			SHADER_PARAMETER(FUintVector2, ViewMin)
			SHADER_PARAMETER(FUintVector2, ViewMax)
			SHADER_PARAMETER_RDG_BUFFER_SRV(StructuredBuffer<uint>, Tiles)
			SHADER_PARAMETER_RDG_TEXTURE_UAV(RWTexture2D<float4>, SceneColor)
		END_SHADER_PARAMETER_STRUCT()

		static bool ShouldCompilePermutation(const FGlobalShaderPermutationParameters& Parameters)
		{
			return IsFeatureLevelSupported(Parameters.Platform, ERHIFeatureLevel::SM5);
		}
		static void ModifyCompilationEnvironment(const FGlobalShaderPermutationParameters& Parameters, FShaderCompilerEnvironment& OutEnvironment)
		{
			OutEnvironment.SetDefine(TEXT("TILE_SIZE"), TileSize);
			OutEnvironment.CompilerFlags.Add(CFLAG_AllowTypedUAVLoads);		// the colour is read and written in one step
		}
	};
	IMPLEMENT_GLOBAL_SHADER(FFM27LampContactCS, "/Plugin/FM27LiveBridge/FM27LampContact.usf", "MainCS", SF_Compute);

	FFM27LampContact Now;	// render thread
}

FIntRect FM27PartOfPicture(const FBox& Box, const FMatrix& WorldToClip, const FIntPoint& Size)
{
	constexpr double Nearest = 1.0;		// cm in front of the camera
	FVector2D Low(1.0, 1.0), High(-1.0, -1.0);
	bool bAny = false;
	auto Add = [&](const FVector4& P)
	{
		const FVector2D At(P.X / P.W, P.Y / P.W);
		Low = FVector2D::Min(Low, At);
		High = FVector2D::Max(High, At);
		bAny = true;
	};
	FVector4 Corners[8];
	for (int32 k = 0; k < 8; ++k)
	{
		Corners[k] = WorldToClip.TransformPosition(FVector((k & 1) ? Box.Max.X : Box.Min.X, (k & 2) ? Box.Max.Y : Box.Min.Y, (k & 4) ? Box.Max.Z : Box.Min.Z));
		if (Corners[k].W >= Nearest)
		{
			Add(Corners[k]);
		}
	}
	// A box that reaches behind the camera is cut off right in front of it
	for (int32 k = 0; k < 8; ++k)
	{
		for (int32 Side = 1; Side < 8; Side *= 2)
		{
			const FVector4 &A = Corners[k], &B = Corners[k | Side];
			if ((k & Side) == 0 && (A.W < Nearest) != (B.W < Nearest))
			{
				FVector4 P = A + (B - A) * ((Nearest - A.W) / (B.W - A.W));
				P.W = Nearest;
				Add(P);
			}
		}
	}
	if (!bAny)
	{
		return FIntRect();
	}
	Low = FVector2D::Max(Low, FVector2D(-2.0, -2.0));		// far beside the picture, before it goes into whole numbers
	High = FVector2D::Min(High, FVector2D(2.0, 2.0));
	FIntRect Part(FMath::FloorToInt32((Low.X * 0.5 + 0.5) * Size.X), FMath::FloorToInt32((0.5 - High.Y * 0.5) * Size.Y),
		FMath::CeilToInt32((High.X * 0.5 + 0.5) * Size.X), FMath::CeilToInt32((0.5 - Low.Y * 0.5) * Size.Y));
	Part.Clip(FIntRect(FIntPoint::ZeroValue, Size));
	return Part.Width() > 0 && Part.Height() > 0 ? Part : FIntRect();		// a box beside the picture leaves an empty part outside it
}

void FM27SetLampContact(FFM27LampContact&& What)
{
	ENQUEUE_RENDER_COMMAND(FM27SetLampContact)([What = MoveTemp(What)](FRHICommandListImmediate&) mutable
	{
		Now = MoveTemp(What);
	});
}

void FFM27SmoothingExtension::PrePostProcessPass_RenderThread(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessingInputs& Inputs)
{
	FM27ShadeNow = nullptr;		// the one of the last picture is gone
	if (!View.bIsGameView || View.bIsSceneCapture || !Inputs.SceneTextures)
	{
		return;
	}
	const FRDGTextureRef Color = Inputs.SceneTextures->GetContents()->SceneColorTexture;
	if (!Color || !EnumHasAnyFlags(Color->Desc.Flags, TexCreate_UAV))
	{
		return;
	}
	const ISceneViewFamilyScreenPercentage* Scale = View.Family->GetScreenPercentageInterface();
	if (!Scale || !FMath::IsNearlyEqual(Scale->GetResolutionFractionsUpperBound()[GDynamicPrimaryResolutionFraction], 1.0f, 0.001f)
		|| !FMath::IsNearlyEqual(View.Family->SecondaryViewFraction, 1.0f))
	{
		return;		// pixels would not be where they are worked out to be
	}
	FM27ShadeNow = FM27DrawPlayerShade(GraphBuilder, View, Inputs, Color);
	if (Now.Lamps.IsEmpty() || Now.Around.IsEmpty() || !View.Family->EngineShowFlags.ContactShadows)
	{
		return;
	}
	const FIntRect ViewRect = View.UnscaledViewRect;
	const FIntPoint Size = ViewRect.Size();
	const FIntPoint Grid = FIntPoint::DivideAndRoundUp(Size, TileSize);
	const FMatrix WorldToClip = View.ViewMatrices.GetViewProjectionMatrix();
	TBitArray<> Marked(false, Grid.X * Grid.Y);
	auto Mark = [&](const FBox& Box)
	{
		const FIntRect Part = FM27PartOfPicture(Box, WorldToClip, Size);
		for (int32 Y = Part.Min.Y / TileSize; Y * TileSize < Part.Max.Y; ++Y)
		{
			for (int32 X = Part.Min.X / TileSize; X * TileSize < Part.Max.X; ++X)
			{
				Marked[Y * Grid.X + X] = true;
			}
		}
	};
	const double HeightAtOne = 2.0 / FMath::Max(View.ViewMatrices.GetProjectionMatrix().M[1][1], 0.01);
	for (const FBox& Box : Now.Around)
	{
		// The thing itself, and the ground as far around it as a ray reaches
		const double Away = WorldToClip.TransformPosition(Box.GetCenter()).W;
		const double Reach = FMath::Clamp(Away * HeightAtOne * Now.RayLength, 5.0, 1000.0);
		Mark(Box);
		Mark(FBox(Box.Min - FVector(Reach, Reach, 0.0), FVector(Box.Max.X + Reach, Box.Max.Y + Reach, FMath::Min(Box.Max.Z, 10.0))));
	}
	TArray<uint32> Tiles;
	for (TConstSetBitIterator<> It(Marked); It; ++It)
	{
		Tiles.Add(static_cast<uint32>(It.GetIndex() % Grid.X) | (static_cast<uint32>(It.GetIndex() / Grid.X) << 16));
	}
	if (Tiles.IsEmpty() || Tiles.Num() > GRHIMaxDispatchThreadGroupsPerDimension.X)
	{
		return;
	}

	FFM27LampContactCS::FParameters* P = GraphBuilder.AllocParameters<FFM27LampContactCS::FParameters>();
	P->View = View.ViewUniformBuffer;
	P->SceneTextures = CreateSceneTextureShaderParameters(GraphBuilder, View, ESceneTextureSetupMode::SceneDepth | ESceneTextureSetupMode::GBuffers);	// not the colour, it is written here
	P->Lamps = FMath::Min(Now.Lamps.Num(), MaxLamps);
	for (uint32 k = 0; k < P->Lamps; ++k)
	{
		const FFM27LampContact::FLamp& Lamp = Now.Lamps[k];
		P->LampPlace[k] = FVector4f(FVector3f(Lamp.Place + View.ViewMatrices.GetPreViewTranslation()), 1.0f / FMath::Max(Lamp.ReachCm, 1.0f));
		P->LampToward[k] = FVector4f(Lamp.Toward, Lamp.CosOuter);
		P->LampPower[k] = FVector4f(Lamp.Power.R, Lamp.Power.G, Lamp.Power.B, 1.0f / FMath::Max(Lamp.CosInner - Lamp.CosOuter, 0.0001f));
	}
	P->RayLength = Now.RayLength;
	P->Gloss = Now.Gloss;
	P->ViewMin = FUintVector2(ViewRect.Min.X, ViewRect.Min.Y);
	P->ViewMax = FUintVector2(ViewRect.Max.X, ViewRect.Max.Y);
	P->Tiles = GraphBuilder.CreateSRV(CreateStructuredBuffer(GraphBuilder, TEXT("FM27.LampContact.Tiles"), sizeof(uint32), Tiles.Num(), Tiles.GetData(), Tiles.Num() * sizeof(uint32)));
	P->SceneColor = GraphBuilder.CreateUAV(Color);
	TShaderMapRef<FFM27LampContactCS> Shader(GetGlobalShaderMap(View.GetFeatureLevel()));
	FComputeShaderUtils::AddPass(GraphBuilder, RDG_EVENT_NAME("FM27 lamp contact, %d tiles", Tiles.Num()), Shader, P, FIntVector(Tiles.Num(), FMath::Square(TileSize / 8), 1));
}
