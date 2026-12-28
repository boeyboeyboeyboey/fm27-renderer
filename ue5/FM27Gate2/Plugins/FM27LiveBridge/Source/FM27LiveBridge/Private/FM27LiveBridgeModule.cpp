#include "FM27LiveBridgeModule.h"
#include "FM27HairColours.h"

DEFINE_LOG_CATEGORY(LogFM27LiveBridge);

void FFM27LiveBridgeModule::StartupModule()
{
}

void FFM27LiveBridgeModule::ShutdownModule()
{
	FM27HairColours::Stop();
}

IMPLEMENT_MODULE(FFM27LiveBridgeModule, FM27LiveBridge)
