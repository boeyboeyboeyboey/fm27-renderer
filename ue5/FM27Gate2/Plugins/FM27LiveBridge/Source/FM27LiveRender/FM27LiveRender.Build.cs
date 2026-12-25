using UnrealBuildTool;

/** Own shaders. A module of its own, because shaders have to be there before the engine starts (PostConfigInit), long before the rest of the plugin. */
public class FM27LiveRender : ModuleRules
{
	public FM27LiveRender(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
		PrivateDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine", "Projects", "RenderCore", "Renderer", "RHI" });
	}
}
