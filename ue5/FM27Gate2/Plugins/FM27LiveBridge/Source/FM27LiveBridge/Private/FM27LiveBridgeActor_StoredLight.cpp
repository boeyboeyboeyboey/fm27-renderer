#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"

#include "ComponentRecreateRenderStateContext.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/ReflectionCaptureComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/MapBuildDataRegistry.h"
#include "Engine/PointLight.h"
#include "Engine/SkyLight.h"
#include "Engine/SphereReflectionCapture.h"
#include "Engine/SpotLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "PrecomputedVolumetricLightmap.h"
#include "Rendering/SkyAtmosphereCommonData.h"
#include "RenderingThread.h"
#include "RHICommandList.h"
#include "UObject/UObjectIterator.h"

static TAutoConsoleVariable<int32> CVarFM27StoredLight(
	TEXT("r.FM27.StoredLight"),
	0,
	TEXT("Without ray tracing: 1 = sky and bounce light come from Saved/StoredLight/<stadium>_<kind of light>.bin if it exists, 0 = the same sky light everywhere, 2 = also write what a new calculation needs."),
	ECVF_Default);

void AFM27LiveBridgeActor::UpdateStoredLightIfDue()
{
	if (bStoredLightDue || CVarFM27StoredLight.GetValueOnGameThread() != StoredLightSetting)
	{
		bStoredLightDue = false;
		UpdateStoredLight();
	}
}

void AFM27LiveBridgeActor::RemoveStoredLight()
{
	if (!StoredLight)
	{
		return;
	}
	FPrecomputedVolumetricLightmapData* Data = StoredLight->Data;
	StoredLight->RemoveFromScene(GetWorld() ? GetWorld()->Scene : nullptr);
	if (Data)
	{
		// Not left to the garbage collection: every load copies all that is still there, so a few quick changes took gigabytes.
		BeginReleaseResource(Data);
	}
	FlushRenderingCommands();	// the render thread still holds both pointers until here
	StoredLight.Reset();
	StoredLightRegistry = nullptr;
}

/** Sky and bounce light worked out beforehand for one stadium and one kind of light, handed to the engine as its volumetric lightmap:
 *  every movable part then reads per pixel how much light reaches that place from each direction. The file holds the engine's own
 *  layout. */
void AFM27LiveBridgeActor::UpdateStoredLight()
{
	UWorld* World = GetWorld();
	USkyLightComponent* Sky = SkyLightActor ? SkyLightActor->GetLightComponent() : nullptr;
	const UDirectionalLightComponent* Sun = KeyLightActor ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr;
	if (!World || !World->Scene || !Sky || !Sun || World->WorldType != EWorldType::Game)
	{
		return;
	}
	StoredLightSetting = CVarFM27StoredLight.GetValueOnGameThread();
	// ProjectSavedDir() is in the user profile with -game.
	const FString Folder = FPaths::Combine(FPaths::ProjectDir(), TEXT("Saved/StoredLight"));
	const FString Path = FPaths::Combine(Folder, FString::Printf(TEXT("%s_%s.bin"), *ActiveStadiumLabel, *StoredLightKind));
	const FVector ToSun = (Sun->Intensity > 0.0f) ? -Sun->GetDirection() : FVector::ZeroVector;
	if (StoredLightSetting == 2)
	{
		ExportStoredLightInputs(Folder, Path);
	}

	// Made for another sun (more than 8 degrees away), its light would come from the wrong side.
	auto SameSun = [&ToSun](const FVector& Other)
	{
		return Other.IsNearlyZero() == ToSun.IsNearlyZero() && (ToSun.IsNearlyZero() || FVector::DotProduct(Other, ToSun) > 0.99);
	};
	const FString Wanted = (StoredLightSetting != 0 && !StoredLightKind.IsEmpty() && FPaths::FileExists(Path)) ? Path : FString();
	if (Wanted == StoredLightPath && SameSun(StoredLightToSun))
	{
		return;	// also for a file that did not fit: it is read again only when something changes
	}
	const bool bHad = StoredLight.IsValid();
	RemoveStoredLight();
	StoredLightPath = Wanted;
	StoredLightToSun = ToSun;

	struct FHeader { int32 Magic; FIntVector Cells; FIntVector Texels; int32 Bricks; FVector3f Min; FVector3f Max; FVector3f ToSun; };
	static_assert(sizeof(FHeader) == 68);
	TArray64<uint8> File;
	bool bLoaded = !Wanted.IsEmpty() && FFileHelper::LoadFileToArray(File, *Wanted) && File.Num() > static_cast<int64>(sizeof(FHeader));
	if (bLoaded)
	{
		const FHeader& Head = *reinterpret_cast<const FHeader*>(File.GetData());
		const int64 Cells = int64(Head.Cells.X) * Head.Cells.Y * Head.Cells.Z, Texels = int64(Head.Texels.X) * Head.Texels.Y * Head.Texels.Z;
		bLoaded = Head.Magic == 0x334D4C46 && Head.Cells.GetMin() > 0 && Head.Texels.GetMin() > 0 && Head.Cells.GetMax() <= 1024 && Head.Texels.GetMax() <= 2048
			&& File.Num() == static_cast<int64>(sizeof(FHeader)) + Cells * 4 + Texels * 33 && SameSun(FVector(Head.ToSun));
		if (bLoaded)
		{
			StoredLightRegistry = NewObject<UMapBuildDataRegistry>(this, NAME_None, RF_Transient);
			FPrecomputedVolumetricLightmapData& Data = StoredLightRegistry->AllocateLevelPrecomputedVolumetricLightmapBuildData(FGuid::NewGuid());
			Data.InitializeOnImport(FBox(FVector(Head.Min), FVector(Head.Max)), 4);
			const uint8* Read = File.GetData() + sizeof(FHeader);
			auto Fill = [&Read](FVolumetricLightmapDataLayer& Layer, EPixelFormat Format, int64 Bytes)
			{
				Layer.Format = Format;
				Layer.Resize(static_cast<int32>(Bytes));
				FMemory::Memcpy(Layer.Data.GetData(), Read, Bytes);
				Read += Bytes;
			};
			Data.IndirectionTextureDimensions = Head.Cells;
			Data.BrickDataDimensions = Head.Texels;
			Fill(Data.IndirectionTexture, PF_R8G8B8A8_UINT, Cells * 4);
			Fill(Data.BrickData.AmbientVector, PF_FloatR11G11B10, Texels * 4);
			for (FVolumetricLightmapDataLayer& Layer : Data.BrickData.SHCoefficients)
			{
				Fill(Layer, PF_R8G8B8A8, Texels * 4);
			}
			Fill(Data.BrickData.SkyBentNormal, PF_R8G8B8A8, Texels * 4);
			Fill(Data.BrickData.DirectionalLightShadowing, PF_G8, Texels);
			Data.FinalizeImport();
			StoredLight = MakeShared<FPrecomputedVolumetricLightmap>();
			StoredLight->AddToScene(World->Scene, StoredLightRegistry, &Data, true);
			StoredLightToSun = FVector(Head.ToSun);
		}
	}
	if (bLoaded || bHad)
	{
		// The volume holds the sky's light too. A stationary sky light with shadows takes its share per place from the volume, which
		// says none, so only its reflections are left.
		Sky->CastShadows = bLoaded;
		Sky->Mobility = bLoaded ? EComponentMobility::Stationary : EComponentMobility::Movable;
		// Parts choose their shader when they enter the scene.
		TArray<UActorComponent*> Parts = { Sky };
		for (UPrimitiveComponent* Part : TObjectRange<UPrimitiveComponent>())
		{
			if (Part->GetWorld() == World)
			{
				Parts.Add(Part);
			}
		}
		FGlobalComponentRecreateRenderStateContext RecreateParts(Parts);
		if (bStadiumRoofBlocksLamps || bStadiumRoofClosed)
		{
			// A lamp only shades parts that were there before it (r.Visibility.LocalLightPrimitiveInteraction with MegaLights in
			// the project), so the lamps enter again, at the end of this frame. Elsewhere their shadows do not show.
			for (ASpotLight* Lamp : FloodLightActors)
			{
				Lamp->GetLightComponent()->MarkRenderStateDirty();
			}
		}
	}
	UReflectionCaptureComponent* Mirror = PitchReflectionCaptureActor ? PitchReflectionCaptureActor->GetCaptureComponent() : nullptr;
	if (Mirror && (bLoaded || bHad))
	{
		Mirror->RefreshCapture(true, false);	// it was taken in the light before
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Stored light: %s"), bLoaded ? *StoredLightPath : *FString::Printf(TEXT("none for '%s' %s"), *ActiveStadiumLabel, *StoredLightKind));
}

/** What a new calculation needs to know: sun and lamps (.light), the captured sky (.sky) and where people sit (.crowd). */
void AFM27LiveBridgeActor::ExportStoredLightInputs(const FString& Folder, const FString& Path)
{
	USkyLightComponent* Sky = SkyLightActor->GetLightComponent();
	const UDirectionalLightComponent* Sun = Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent());
	FlushRenderingCommands();
	const FVector ToSun = -Sun->GetDirection();
	const FLinearColor SunLux = Sun->GetColoredLightBrightness()
		* ((SkyAtmosphereComp && Sun->IsUsedAsAtmosphereSunLight()) ? FAtmosphereSetup(*SkyAtmosphereComp).GetTransmittanceAtGroundLevel(ToSun) : FLinearColor::White);
	FString Text = FString::Printf(TEXT("%.5f %.5f %.5f %.1f %.1f %.1f\n"), ToSun.X, ToSun.Y, ToSun.Z, SunLux.R, SunLux.G, SunLux.B);
	auto AddLamp = [&Text](const ALight* Actor)
	{
		const UPointLightComponent* Lamp = IsValid(Actor) ? Cast<UPointLightComponent>(Actor->GetLightComponent()) : nullptr;
		if (!Lamp || Lamp->Intensity <= 0.0f)
		{
			return;
		}
		// Candela, or lux for lamps without inverse square falloff.
		const FLinearColor Power = Lamp->GetColoredLightBrightness() * (Lamp->IndirectLightingIntensity * (Lamp->bUseInverseSquaredFalloff ? 1.0e-4f : 1.0f));
		const USpotLightComponent* Spot = Cast<USpotLightComponent>(Lamp);
		const FVector At = Lamp->GetComponentLocation(), Aim = Lamp->GetForwardVector();
		Text += FString::Printf(TEXT("%.0f %.0f %.0f %.5f %.5f %.5f %.0f %.5f %.5f %.1f %.1f %.1f %d %.3f %d %d\n"), At.X, At.Y, At.Z, Aim.X, Aim.Y, Aim.Z, Lamp->AttenuationRadius,
			Spot ? FMath::Cos(FMath::DegreesToRadians(Spot->InnerConeAngle)) : -2.0f, Spot ? FMath::Cos(FMath::DegreesToRadians(Spot->OuterConeAngle)) : -3.0f,
			Power.R, Power.G, Power.B, Lamp->bUseInverseSquaredFalloff ? 1 : 0, Lamp->LightFalloffExponent, Lamp->bUseInverseSquaredFalloff && Spot ? 1 : 0, Lamp->IESTexture ? 1 : 0);
	};
	for (const ASpotLight* Lamp : FloodLightActors)
	{
		AddLamp(Lamp);
	}
	for (const APointLight* Lamp : StandCanopyLightActors)
	{
		AddLamp(Lamp);
	}
	FFileHelper::SaveStringToFile(Text, *FPaths::ChangeExtension(Path, TEXT("light")), FFileHelper::EEncodingOptions::ForceAnsi);

	if (const FTexture* SkyTexture = Sky->GetProcessedSkyTexture())
	{
		// 16 x 16 per cube side, in the light's own units.
		const FLinearColor Tint = FLinearColor(Sky->GetLightColor()) * Sky->Intensity;
		TArray<FVector3f> Cells;
		Cells.SetNumZeroed(6 * 16 * 16);
		ENQUEUE_RENDER_COMMAND(FM27ReadSky)([SkyTexture, &Cells](FRHICommandListImmediate& RHICmdList)
		{
			const int32 Size = SkyTexture->GetSizeX();
			for (int32 Face = 0; Face < 6 && Size >= 16; ++Face)
			{
				TArray<FFloat16Color> Pixels;
				RHICmdList.ReadSurfaceFloatData(SkyTexture->TextureRHI, FIntRect(0, 0, Size, Size), Pixels, static_cast<ECubeFace>(Face), 0, 0);
				for (int32 Pixel = 0; Pixel < Pixels.Num(); ++Pixel)
				{
					const int32 Cell = Face * 256 + (Pixel / Size) * 16 / Size * 16 + (Pixel % Size) * 16 / Size;
					Cells[Cell] += FVector3f(Pixels[Pixel].R.GetFloat(), Pixels[Pixel].G.GetFloat(), Pixels[Pixel].B.GetFloat()) * (256.0f / (Size * Size));
				}
			}
		});
		FlushRenderingCommands();
		for (FVector3f& Cell : Cells)
		{
			Cell *= FVector3f(Tint.R, Tint.G, Tint.B);
		}
		FFileHelper::SaveArrayToFile(TArrayView<const uint8>(reinterpret_cast<const uint8*>(Cells.GetData()), Cells.Num() * sizeof(FVector3f)), *FPaths::ChangeExtension(Path, TEXT("sky")));
	}
	if (CrowdSpectatorISM && CrowdSpectatorISM->GetStaticMesh() && CrowdSpectatorISM->GetInstanceCount() > 0)
	{
		// Eight corners per person.
		TArray<FVector3f> Corners;
		const FBox Body = CrowdSpectatorISM->GetStaticMesh()->GetBoundingBox();
		for (int32 Index = 0; Index < CrowdSpectatorISM->GetInstanceCount(); ++Index)
		{
			FTransform At;
			CrowdSpectatorISM->GetInstanceTransform(Index, At, true);
			for (int32 Corner = 0; Corner < 8; ++Corner)
			{
				Corners.Add(FVector3f(At.TransformPosition(FVector((Corner & 1) ? Body.Max.X : Body.Min.X, (Corner & 2) ? Body.Max.Y : Body.Min.Y, (Corner & 4) ? Body.Max.Z : Body.Min.Z))));
			}
		}
		FFileHelper::SaveArrayToFile(TArrayView<const uint8>(reinterpret_cast<const uint8*>(Corners.GetData()), Corners.Num() * sizeof(FVector3f)), *FPaths::Combine(Folder, ActiveStadiumLabel + TEXT(".crowd")));
	}
}
