#include "FM27Smoothing.h"

#include "Interfaces/IPluginManager.h"
#include "Misc/CoreDelegates.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "ShaderCore.h"

class FFM27LiveRenderModule : public IModuleInterface
{
	TSharedPtr<FFM27SmoothingExtension, ESPMode::ThreadSafe> Smoothing;
	FDelegateHandle EngineReady;

	virtual void StartupModule() override
	{
		AddShaderSourceDirectoryMapping(TEXT("/Plugin/FM27LiveBridge"), FPaths::Combine(IPluginManager::Get().FindPlugin(TEXT("FM27LiveBridge"))->GetBaseDir(), TEXT("Shaders")));
		EngineReady = FCoreDelegates::GetOnPostEngineInit().AddLambda([this]()
		{
			Smoothing = FSceneViewExtensions::NewExtension<FFM27SmoothingExtension>();
		});
	}

	virtual void ShutdownModule() override
	{
		FCoreDelegates::GetOnPostEngineInit().Remove(EngineReady);
		Smoothing.Reset();
	}
};

IMPLEMENT_MODULE(FFM27LiveRenderModule, FM27LiveRender)
