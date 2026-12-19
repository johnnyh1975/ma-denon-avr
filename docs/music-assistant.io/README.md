# Draft for music-assistant.io

The documentation page for the provider, for a pull request against the `beta` branch of
[music-assistant/music-assistant.io](https://github.com/music-assistant/music-assistant.io) once
the provider is accepted. Following its CONTRIBUTING.md (Adding a player provider):

1. `denon-avr.md` goes to `src/content/docs/player-support/denon-avr.md`.
2. The icon (`music_assistant/providers/denon_avr/icon.svg`) goes to
   `public/assets/icons/denon-avr-icon.svg`.
3. Tile entry in `src/data/players.ts`, alphabetical by name:

   ```ts
   {
     name: "Denon & Marantz AVR",
     slug: "player-support/denon-avr",
     icon: "/assets/icons/denon-avr-icon.svg",
     categories: ["commercial"],
   },
   ```

4. Row in `src/data/player-capabilities.ts` (audio over AirPlay; check each column against
   "What the columns mean" before submitting):

   ```ts
   {
     slug: "player-support/denon-avr",
     sampleRate: "44.1kHz/16 bits",
     values: {
       hiRes: false,
       lossless: true,
       perfectSync: false,
       syncCorrection: false,
       crossfade: true,
       stereoPair: false,
       deviceButton: false,
       deviceVoice: false,
       playerOptions: true,
     },
   },
   ```

Before submitting: check that the setting names still match `strings.json`, and drop the known
issue about HTTPS receivers once denonavr handles them.
