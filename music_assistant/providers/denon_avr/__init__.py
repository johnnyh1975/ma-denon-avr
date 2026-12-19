"""
Denon & Marantz AVR player provider for Music Assistant.

Controls Denon and Marantz AV receivers over their network interface: power, volume,
mute, input, sound mode and the sound settings (tone control, Audyssey, dimmer, sleep
timer, eco mode) as player options. The provider plays no audio itself. Music Assistant
plays to the receiver over AirPlay (or DLNA, or Sendspin riding on AirPlay), and the
players controller puts both on one player. See README.md for the design.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import DenonAvrProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

# grouping runs over the audio protocols (AirPlay, Sendspin), not over this provider
SUPPORTED_FEATURES: set[ProviderFeature] = set()


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the provider with its configuration."""
    return DenonAvrProvider(mass, manifest, config, SUPPORTED_FEATURES)
