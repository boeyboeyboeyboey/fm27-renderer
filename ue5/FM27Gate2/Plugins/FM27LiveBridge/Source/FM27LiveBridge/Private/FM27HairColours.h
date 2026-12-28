#pragma once

/** Gives face pack heads whose strands were left in a plain grey the colour of their painted hair, while their picture is loaded. */
namespace FM27HairColours
{
	/** Listens to the loader from now on. Game thread, any number of times. */
	void Start();

	/** No longer, when the plugin is unloaded. */
	void Stop();
}
