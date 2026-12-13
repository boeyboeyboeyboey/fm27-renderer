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
			"Slate",
			"SlateCore",
			"ImageWrapper",
			"XmlParser",
			"Json",
			"JsonUtilities",
			"glTFRuntime",
		});
	}
}
