using UnrealBuildTool;
using System.Collections.Generic;

public class FM27Gate2EditorTarget : TargetRules
{
	public FM27Gate2EditorTarget(TargetInfo Target) : base(Target)
	{
		Type = TargetType.Editor;
		DefaultBuildSettings = BuildSettingsVersion.V7;
		IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_8;
		ExtraModuleNames.Add("FM27Gate2");
	}
}
