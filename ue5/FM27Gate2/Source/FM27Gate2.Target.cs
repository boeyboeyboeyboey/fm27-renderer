using UnrealBuildTool;
using System.Collections.Generic;

public class FM27Gate2Target : TargetRules
{
	public FM27Gate2Target(TargetInfo Target) : base(Target)
	{
		Type = TargetType.Game;
		DefaultBuildSettings = BuildSettingsVersion.V7;
		IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_8;
		ExtraModuleNames.Add("FM27Gate2");
	}
}
