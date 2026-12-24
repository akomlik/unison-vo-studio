from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

from unison_vo_studio.engine import (
    discover_folder_scripts,
    load_script_as_deck,
    master_take_into_folder,
    save_edited_script,
)


def _write_tone_wav(path: Path, dur_s: float = 5.5, sr: int = 48000) -> None:
    n = int(dur_s * sr)
    # Simulate DJI single-TX stereo (c0 silent, c1 voice tone after 3.0s countdown)
    frames = []
    for i in range(n):
        t = i / sr
        val = int(9000 * math.sin(2 * math.pi * 220 * t)) if t >= 2.9 else 0
        frames.extend((0, val))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(struct.pack(f"<{len(frames)}h", *frames))


def test_folder_discovery_edit_and_cue_slicing(tmp_path: Path) -> None:
    ns = {
        "en": {
            "cue01_open": "First sentence here.",
            "cue02_close": "Second sentence here.",
        },
        "ru": {
            "cue01_open": "Первая фраза.",
        },
    }
    (tmp_path / "narration_scripts.json").write_text(json.dumps(ns, ensure_ascii=False), encoding="utf-8")

    scripts = discover_folder_scripts(tmp_path)
    assert len(scripts) == 1
    assert scripts[0]["kind"] == "narration_json"
    assert scripts[0]["langs"] == ["en", "ru"]

    deck, _ = load_script_as_deck(tmp_path, "narration_scripts.json", lang="en")
    assert len(deck["phrases"]) == 2
    assert deck["all_cues"] == ["cue01_open", "cue02_close"]

    # Edit cue02 only and verify cue01 remains intact
    save_edited_script(
        folder=tmp_path,
        rel_path="narration_scripts.json",
        script_kind="narration_json",
        lang="en",
        title="Edited",
        phrases=[{"cue_key": "cue02_close", "text": "Updated closing line."}],
        cue_filter="cue02_close",
    )
    reloaded = json.loads((tmp_path / "narration_scripts.json").read_text(encoding="utf-8"))
    assert reloaded["en"]["cue01_open"] == "First sentence here."
    assert reloaded["en"]["cue02_close"] == "Updated closing line."

    # Verify folder-local recording output + per-cue slicing into <folder>/human_vo/
    raw_in = tmp_path / "raw_dji.wav"
    _write_tone_wav(raw_in, dur_s=6.5)
    res = master_take_into_folder(
        raw_in,
        tmp_path,
        script_kind="narration_json",
        target_stem="test_walkthrough_en",
        lang="en",
        cue_windows=[
            {"cue_key": "cue01_open", "start_s": 3.0, "end_s": 4.2},
            {"cue_key": "cue02_close", "start_s": 4.8, "end_s": 5.9},
        ],
        playback_rate=1.0,
        sync_agvs_build=False,
    )
    assert Path(res["m4a_path"]).exists()
    assert res["sliced_cue_count"] == 2
    cue1_wav = tmp_path / "human_vo" / "voiceover_en_cue01_open.wav"
    cue2_wav = tmp_path / "human_vo" / "voiceover_en_cue02_close.wav"
    assert cue1_wav.exists()
    assert cue2_wav.exists()
    # Verify AGVS studio-dry / human-vo provenance stamp so AGVS never re-applies 9.2 kHz TTS lowpass or single-pass AGC
    assert cue1_wav.with_suffix(".wav.studio_dry").exists()
    assert "agvs_human_vo=1" in cue1_wav.with_suffix(".wav.studio_dry").read_text(encoding="utf-8")
