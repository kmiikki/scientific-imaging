## AcousticFocusStage – Documentation (English)

**Purpose:**
The AcousticFocusStage is a post-processing stage for rpicam-apps that provides acoustic feedback based on the libcamera Focus Figure of Merit (FoM).
This allows you to find the optimal focus point of a manual lens **without needing to look at or interpret the preview image**.

### Features

- Plays a sine tone via the Raspberry Pi’s audio output.
- The tone’s frequency is mapped to the current Focus FoM value (frequency rises or falls as FoM rises or falls).
- No visual contact with the preview is required.
- The tone is triggered once per second for a configurable duration.
- All parameters (frequency range, mapping type, duration, etc.) can be configured via JSON.
- **Note:** You must use an external USB sound card, HDMI audio, or another supported audio device for this stage to function.

### Dependencies

Install the following packages:

```sh
sudo apt update
sudo apt install sox libsox-fmt-all
```

### Build Instructions

1. Add `acoustic_focus_stage.cpp` to your `post_processing_stages` directory.
2. Add the stage to your `meson.build`:
   ```meson
   core_postproc_src = files([
       ...
       'acoustic_focus_stage.cpp',
   ])
   postproc_assets += files([
       ...
       assets_dir / 'acoustic_focus.json',
   ])
   ```
3. Rebuild and install:
   ```sh
   meson compile -C build
   sudo meson install -C build
   ```

### Configuration

Create a config file `acoustic_focus.json` (example):

```json
{
  "acoustic_focus": [
    {
      "stage": "acoustic_focus",
      "minFoM": 1,
      "maxFoM": 2000,
      "minFreq": 300,
      "maxFreq": 5000,
      "duration": 0.1,
      "mapping": "log",
      "description": "mapping values are log (logarithmic) or linear"
    }
  ]
}
```

- `minFoM`, `maxFoM`: Range of Figure of Merit values to map.
- `minFreq`, `maxFreq`: Frequency range for the output tone (Hz).
- `duration`: Tone duration in seconds.
- `mapping`: `"log"` for logarithmic mapping, `"linear"` for linear mapping.

### Usage

1. Start rpicam-vid with:
   ```sh
   rpicam-vid --post-process-config assets/acoustic_focus.json
   ```
2. Adjust focus on your manual lens. The tone’s pitch will rise or fall as the focus improves or worsens.

---


The alternate example uses minFreq=400 and maxFreq=2000 Hz instead of 300/5000 Hz; both are configurable example ranges. Mapping may be log or linear.
