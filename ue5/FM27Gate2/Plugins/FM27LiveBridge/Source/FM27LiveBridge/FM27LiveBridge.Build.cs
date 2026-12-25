using UnrealBuildTool;

public class FM27LiveBridge : ModuleRules
{
	public FM27LiveBridge(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(new string[]
		{
			"Core",
			"CoreUObject",
			"Engine",
			"CinematicCamera",
			"InputCore",
		});

		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"RenderCore",
			"RHI",
			"D3D12RHI",
			"Slate",
			"SlateCore",
			"ImageWrapper",
			"XmlParser",
			"Json",
			"JsonUtilities",
			"glTFRuntime",
			"FM27LiveRender",
			"MeshDescription",
			"SkeletalMeshDescription",
			"StaticMeshDescription",
		});

		if (Target.Platform == UnrealTargetPlatform.Win64)
		{
			AddEngineThirdPartyPrivateStaticDependencies(Target, "DX12");
		}
	}
}
