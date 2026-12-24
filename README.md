# Unison VO Studio (`unison-vo-studio`)

Universal, folder-centric **Unison Diction & Voice-Over Karaoke Booth** for macOS.

Point it at **any project or script folder** on disk:
- **AGVS Prototype Schema (`narration_scripts.json`):** Loads multi-language (`en`, `ru`, `ua`, `es`, ...) cue scripts + `tts_phonetics`, synthesizes frame-accurate native California diction guide tracks (`Charon`, `Orus`, `Puck` via `gemini-3.8-flash-tts`), edits & saves directly back to `narration_scripts.json`, and saves `-16.0 LUFS` broadcast-mastered `48 kHz` human recordings into `<folder>/human_vo/` (auto-slicing full walkthrough takes into per-cue `voiceover_<lang>_<cue_key>.wav` files!).
- **Generic Script Files (`*.json`, `decks/*.json`, `*.md`, `*.txt`):** Works equally on standalone speeches, self-talk scripts, podcasts, or presentation voice-overs—saving guides to `<folder>/guides/` and mastered recordings to `<folder>/recordings/`.
- **Native macOS CoreAudio + AVFoundation Engine:** Zero-dependency `CoreAudio.framework` routing automatically locks **Output → AirPods Stereo** and **Input → USB Wireless Mic (`DJI Mic Mini / Wireless Mic Rx`)**, recording uncompressed `48 kHz` PCM (`STUDIO_DRY_CORE_FILTER` + `-16.0 LUFS` loudness normalization) with single-transmitter stereo channel auto-detection.
- **Optional AGVS Build-Cache Coordination:** When the opened folder is an **Antigravity Video Studio** movie project (`04_Project_Catalog/YEAR/<slug>`), per-cue recordings in `<project>/human_vo/voiceover_<lang>_<cue>.wav` optionally sync straight into AGVS's active build cache (`Movies/Cache_And_Previews/build/...`) and are automatically honored by `agvs_core.voice_profile` without AI TTS overwriting human takes.

## Quick Start

```bash
pip install -e /Users/akomlik/src/unison-vo-studio
unison-vo --folder /path/to/any/script_or_movie_folder
```
