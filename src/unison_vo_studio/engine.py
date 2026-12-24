"""
Universal Folder-Centric Script Loader, Gemini TTS Diction Guide Synthesizer,
and -16.0 LUFS Broadcast Human Voice Mastering & Per-Cue Slicer.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
import wave
from pathlib import Path
from typing import Any, Optional

SAMPLE_RATE = 24000
LEAD_IN_S = 3.0
PAUSE_NORMAL_S = 1.35
PAUSE_SECTION_S = 2.20
TAIL_PAD_S = 0.95

DEFAULT_DRY_CORE_FILTER = (
    "highpass=f=80,"
    "equalizer=f=180:t=q:w=1.2:g=1.5,"
    "equalizer=f=320:t=q:w=1.8:g=-2.0,"
    "equalizer=f=3400:t=q:w=1.1:g=2.0,"
    "acompressor=threshold=-20dB:ratio=2.5:attack=12:release=140:makeup=2"
)

COACH_VOICES: dict[str, dict[str, str]] = {
    "Charon": {
        "label": "Charon · Crisp California Baritone (Default)",
        "style_en": "clear, natural California conversational storytelling diction, crisp consonants, smooth American vowel linking, warm and articulate",
        "style_ru": "ясная, естественная, тёплая разговорная студийная дикция",
    },
    "Orus": {
        "label": "Orus · Deep Broadcast Studio Baritone",
        "style_en": "warm, resonant West Coast American broadcast baritone with crystal-clear diction and relaxed authority",
        "style_ru": "глубокий, спокойный студийный баритон с чёткой дикцией",
    },
    "Puck": {
        "label": "Puck · Upbeat Conversational California",
        "style_en": "upbeat, friendly native California conversational delivery with clear articulation and lively cadence",
        "style_ru": "живая, бодрая, ясная разговорная подача",
    },
}

IGNORED_JSON_NAMES = {
    "timeline_spec.json",
    "cockpit_spec.json",
    "project_manifest.json",
    "youtube_metadata.json",
    "pre_render_approval.json",
    "lightroom_stills_imported.json",
    "package.json",
    "tsconfig.json",
}

IGNORED_DOC_NAMES = {
    "readme.md",
    "gemini.md",
    "agents.md",
    "skill.md",
    "storyboard.md",
    "qa_audit_report.md",
    "transcript.md",
    "facebook_promo.md",
    "editing_constitution.md",
    "my_digital_brain.md",
}

SPOKEN_LANG_KEYS = ("en", "ru", "ua", "es", "de", "fr", "it", "pt", "tr")

CONFIG_DIR = Path.home() / ".config" / "unison_vo_studio"
STATE_FILE = CONFIG_DIR / "state.json"
GLOBAL_CACHE_DIR = Path.home() / ".cache" / "unison_vo_studio"
PHRASE_CACHE_DIR = GLOBAL_CACHE_DIR / "phrase_cache"


def find_ffmpeg() -> str:
    for candidate in (
        shutil.which("ffmpeg"),
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        "/usr/bin/ffmpeg",
    ):
        if candidate and Path(candidate).exists():
            return str(candidate)
    raise RuntimeError("ffmpeg binary not found in PATH or /opt/homebrew/bin/ffmpeg")


def get_dry_core_filter() -> str:
    try:
        from agvs_core.audio_dsp import STUDIO_DRY_CORE_FILTER

        return STUDIO_DRY_CORE_FILTER
    except Exception:
        return DEFAULT_DRY_CORE_FILTER


def ensure_api_key(active_folder: Optional[Path] = None) -> str:
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]

    try:
        from agvs_core.voice_profile import load_dotenv_if_needed

        load_dotenv_if_needed()
        if os.environ.get("GEMINI_API_KEY"):
            return os.environ["GEMINI_API_KEY"]
    except Exception:
        pass

    env_candidates = [
        CONFIG_DIR / ".env",
    ]
    if active_folder:
        for p in [active_folder, *active_folder.parents]:
            env_candidates.append(p / ".env")
    st = load_studio_state()
    for r in st.get("catalog_roots", []):
        rp = Path(r)
        env_candidates.extend([rp / ".env", rp.parent / ".env"])

    for ef in env_candidates:
        if ef.exists():
            for line in ef.read_text(encoding="utf-8").splitlines():
                ln = line.strip()
                if ln and not ln.startswith("#") and "=" in ln:
                    k, v = ln.split("=", 1)
                    if k.strip() == "GEMINI_API_KEY":
                        val = v.strip().strip("\"'")
                        if val:
                            os.environ["GEMINI_API_KEY"] = val
                            return val

    raise RuntimeError(
        "GEMINI_API_KEY not found. Set GEMINI_API_KEY in environment or ~/.config/unison_vo_studio/.env."
    )


def load_studio_state() -> dict[str, Any]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_folder": "", "recent_folders": [], "catalog_roots": []}


def save_studio_state(state: dict[str, Any]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def record_recent_folder(folder: Path) -> dict[str, Any]:
    resolved = str(folder.expanduser().resolve())
    st = load_studio_state()
    recents = [x for x in st.get("recent_folders", []) if x != resolved and Path(x).exists()]
    recents.insert(0, resolved)
    st["recent_folders"] = recents[:20]
    st["last_folder"] = resolved

    # Auto-remember parent 04_Project_Catalog root when visiting any AGVS movie folder
    for parent in folder.resolve().parents:
        if parent.name == "04_Project_Catalog":
            roots = [x for x in st.get("catalog_roots", []) if Path(x).exists()]
            if str(parent) not in roots:
                roots.insert(0, str(parent))
            st["catalog_roots"] = roots[:5]
            break

    save_studio_state(st)
    return st


def list_catalog_folders(state: Optional[dict[str, Any]] = None) -> list[dict[str, str]]:
    st = state or load_studio_state()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for root_str in st.get("catalog_roots", []):
        root = Path(root_str)
        if not root.exists():
            continue
        for ns in sorted(root.glob("*/*/narration_scripts.json"), reverse=True)[:40]:
            pdir = ns.parent.resolve()
            if str(pdir) not in seen:
                seen.add(str(pdir))
                out.append({"path": str(pdir), "label": f"{pdir.parent.name}/{pdir.name}"})
    return out


def is_agvs_project_folder(folder: Path) -> bool:
    if not (folder / "narration_scripts.json").exists():
        return False
    return (
        (folder / "Storyboard.md").exists()
        or (folder / "timeline_spec.json").exists()
        or any(p.name == "04_Project_Catalog" for p in folder.parents)
    )


def _resolve_agvs_external_dirs(folder: Path) -> tuple[Optional[Path], Optional[Path]]:
    """
    When `folder` is an AGVS catalog project (`04_Project_Catalog/<YEAR>/<project>`), return
    `(external_human_vo_dir, external_guides_dir)` outside Google Drive:
      - `human_vo` -> `~/Movies/<YEAR>/<project>/human_vo` (permanent raw-media vault alongside camera footage)
      - `guides`   -> `~/Movies/Cache_And_Previews/build/<YEAR>/<project>/guides` (regenerable TTS scratch)
    Returns `(None, None)` for non-catalog or standalone script folders.
    """
    try:
        from agvs_core.config import (
            get_project_build_scratch_dir,
            is_catalog_project_dir,
            resolve_project_raw_media_dir,
        )

        if not is_catalog_project_dir(folder):
            return (None, None)
        raw_dir = resolve_project_raw_media_dir(folder, create_if_hot_parent_exists=True)
        ext_human = (raw_dir / "human_vo") if raw_dir is not None else None
        ext_guides = get_project_build_scratch_dir(folder, create=True) / "guides"
        return (ext_human, ext_guides)
    except Exception:
        return (None, None)


def _ensure_symlinked_vault_dir(link_path: Path, target_dir: Path) -> Path:
    """
    Ensure `link_path` inside Google Drive is a 0-byte directory symlink pointing to `target_dir`
    (migrating any pre-existing files from a real `link_path` directory into `target_dir` without data loss).
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    if link_path.is_symlink():
        try:
            if link_path.resolve() == target_dir.resolve():
                return link_path
        except OSError:
            pass
        link_path.unlink(missing_ok=True)
    elif link_path.exists():
        if link_path.is_dir():
            for child in list(link_path.iterdir()):
                dest = target_dir / child.name
                if dest.exists():
                    if child.is_file() and child.stat().st_mtime > dest.stat().st_mtime:
                        shutil.copy2(child, dest)
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                else:
                    shutil.move(str(child), str(dest))
            shutil.rmtree(link_path, ignore_errors=True)
        else:
            link_path.unlink(missing_ok=True)
    link_path.symlink_to(target_dir, target_is_directory=True)
    return link_path


def get_folder_guides_dir(folder: Path) -> Path:
    """Determines where regenerable Karaoke TTS diction guides save (external build scratch for AGVS catalog projects)."""
    folder = folder.expanduser().resolve()
    if is_agvs_project_folder(folder):
        _, ext_guides = _resolve_agvs_external_dirs(folder)
        if ext_guides is not None:
            return _ensure_symlinked_vault_dir(folder / "guides", ext_guides)
    return folder / "guides"


def get_folder_recordings_dir(folder: Path, script_kind: str = "narration_json") -> Path:
    """Determines where human recordings save (symlinked to `~/Movies/<YEAR>/<project>/human_vo` for AGVS catalog projects)."""
    folder = folder.expanduser().resolve()
    if script_kind == "narration_json" or (folder / "narration_scripts.json").exists():
        if is_agvs_project_folder(folder):
            ext_human, _ = _resolve_agvs_external_dirs(folder)
            if ext_human is not None:
                return _ensure_symlinked_vault_dir(folder / "human_vo", ext_human)
        return folder / "human_vo"
    if (folder / "recordings").exists():
        return folder / "recordings"
    if (folder / "my_recordings").exists():
        return folder / "my_recordings"
    return folder / "recordings"


def discover_folder_scripts(folder: Path) -> list[dict[str, Any]]:
    """Discovers all playable/editable VO scripts inside `folder` with zero hardcoded presets."""
    folder = folder.expanduser().resolve()
    items: list[dict[str, Any]] = []

    # 1. Canonical AGVS prototype schema: narration_scripts.json
    ns_path = folder / "narration_scripts.json"
    if ns_path.exists():
        try:
            data = json.loads(ns_path.read_text(encoding="utf-8"))
            langs = [k for k in SPOKEN_LANG_KEYS if isinstance(data.get(k), dict) and data[k]]
            for k, v in data.items():
                if k not in langs and k not in ("default_style", "cue_styles", "tts_phonetics") and isinstance(v, dict) and v:
                    langs.append(k)
            if not langs:
                langs = ["en"]
            items.append(
                {
                    "rel_path": "narration_scripts.json",
                    "kind": "narration_json",
                    "label": f"narration_scripts.json ({'/'.join(x.upper() for x in langs)})",
                    "langs": langs,
                }
            )
        except Exception:
            pass

    # 2. Structured JSON deck files in `<folder>/*.json` or `<folder>/decks/*.json`
    json_candidates: list[Path] = []
    json_candidates.extend(sorted(folder.glob("*.json")))
    if (folder / "decks").is_dir():
        json_candidates.extend(sorted((folder / "decks").glob("*.json")))

    for jp in json_candidates:
        if jp.name == "narration_scripts.json" or jp.name in IGNORED_JSON_NAMES or jp.name.endswith(".manifest.json"):
            continue
        try:
            d = json.loads(jp.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("phrases"), list):
                rel = str(jp.relative_to(folder))
                lg = str(d.get("lang") or "en").lower()
                lbl = d.get("tab_label") or d.get("title") or jp.stem
                items.append(
                    {
                        "rel_path": rel,
                        "kind": "deck_json",
                        "label": f"{lbl} [{rel}]",
                        "langs": [lg],
                    }
                )
        except Exception:
            continue

    # 3. Markdown / Plain-text scripts in `<folder>/*.{md,txt}` or `<folder>/scripts/*.{md,txt}`
    text_candidates: list[Path] = []
    for pat in ("*.txt", "*.md"):
        text_candidates.extend(sorted(folder.glob(pat)))
        if (folder / "scripts").is_dir():
            text_candidates.extend(sorted((folder / "scripts").glob(pat)))

    for tp in text_candidates:
        if tp.name.lower() in IGNORED_DOC_NAMES or tp.name.startswith("."):
            continue
        rel = str(tp.relative_to(folder))
        guess_lang = "ru" if re.search(r"(?:^|[_\-\.])ru(?:[_\-\.]|$)", tp.stem.lower()) else "en"
        items.append(
            {
                "rel_path": rel,
                "kind": "text_file",
                "label": rel,
                "langs": [guess_lang],
            }
        )

    return items


def split_cue_into_breathable_clauses(text: str) -> list[str]:
    """Splits multi-sentence VO cues into natural 1-breath karaoke lines while preserving 1:1 joinability."""
    raw = re.sub(r"\s+", " ", text.strip())
    if not raw:
        return []
    parts = re.split(r"(?<=[.!?])\s+", raw)
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if len(p.split()) > 24 and "—" in p:
            sub = [s.strip() for s in p.split("—") if s.strip()]
            for i, s in enumerate(sub):
                out.append(s + (" —" if i < len(sub) - 1 else ""))
        else:
            out.append(p)
    return out


def load_script_as_deck(
    folder: Path,
    rel_path: str,
    lang: str = "en",
    voice: str = "Charon",
    cue_filter: str = "",
) -> tuple[dict[str, Any], dict[str, str]]:
    folder = folder.expanduser().resolve()
    target = (folder / rel_path).resolve()
    if not str(target).startswith(str(folder)) or not target.exists():
        raise FileNotFoundError(f"Script file not found: {rel_path}")

    if target.name == "narration_scripts.json":
        data = json.loads(target.read_text(encoding="utf-8"))
        avail_langs = [k for k in SPOKEN_LANG_KEYS if isinstance(data.get(k), dict) and data[k]]
        for k, v in data.items():
            if k not in avail_langs and k not in ("default_style", "cue_styles", "tts_phonetics") and isinstance(v, dict) and v:
                avail_langs.append(k)
        if not avail_langs:
            avail_langs = [lang or "en"]
        if lang not in avail_langs:
            lang = avail_langs[0]
        cues = data.get(lang) or {}
        phon = (data.get("tts_phonetics") or {}).get(lang) or {}
        all_cues = list(cues.keys())
        from_cue = cue_filter[5:] if cue_filter.startswith("from:") else ""
        started_from = not bool(from_cue)

        phrases: list[dict[str, Any]] = []
        for ck, ctext in cues.items():
            if from_cue:
                if ck == from_cue:
                    started_from = True
                if not started_from:
                    continue
            elif cue_filter and ck != cue_filter:
                continue
            clauses = split_cue_into_breathable_clauses(str(ctext))
            for idx, cl in enumerate(clauses):
                phrases.append(
                    {
                        "cue_key": ck,
                        "section": f"Cue · {ck}" if idx == 0 else "",
                        "text": cl,
                        "pause_after_s": 1.85 if idx == len(clauses) - 1 else PAUSE_NORMAL_S,
                    }
                )
        if from_cue:
            scope_lbl = f" · From {from_cue} → End"
            slug_suffix = f"_from_{from_cue}"
        elif cue_filter:
            scope_lbl = f" · {cue_filter}"
            slug_suffix = f"_{cue_filter}"
        else:
            scope_lbl = f" · All {len(all_cues)} Cues"
            slug_suffix = ""
        slug_base = re.sub(r"[^a-zA-Z0-9_\-]", "_", f"{folder.name}_{lang}{slug_suffix}")
        return (
            {
                "id": slug_base,
                "script_kind": "narration_json",
                "rel_path": rel_path,
                "folder": str(folder),
                "is_agvs_project": is_agvs_project_folder(folder),
                "cue_filter": cue_filter,
                "all_cues": all_cues,
                "avail_langs": avail_langs,
                "title": f"{folder.name} · {lang.upper()}{scope_lbl}",
                "subtitle": f"{target}",
                "lang": lang,
                "voice": voice,
                "phrases": phrases,
            },
            phon,
        )

    if target.suffix.lower() == ".json":
        d = json.loads(target.read_text(encoding="utf-8"))
        lg = str(d.get("lang") or lang or "en").lower()
        raw_phrases = d.get("phrases") or []
        all_cues = list(dict.fromkeys(str(p.get("cue_key")) for p in raw_phrases if p.get("cue_key")))
        phrases = [p for p in raw_phrases if not cue_filter or p.get("cue_key") == cue_filter]
        return (
            {
                "id": str(d.get("id") or target.stem),
                "script_kind": "deck_json",
                "rel_path": rel_path,
                "folder": str(folder),
                "is_agvs_project": False,
                "cue_filter": cue_filter,
                "all_cues": all_cues,
                "avail_langs": [lg],
                "title": str(d.get("title") or target.stem),
                "subtitle": str(d.get("subtitle") or target),
                "lang": lg,
                "voice": voice,
                "phrases": phrases,
            },
            d.get("tts_phonetics") or {},
        )

    # Plain .md / .txt script parser
    raw_lines = target.read_text(encoding="utf-8").splitlines()
    phrases = []
    pending_sec = ""
    for raw in raw_lines:
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("#"):
            pending_sec = ln.lstrip("#").strip()
            continue
        ln = re.sub(r"^\d+[\.\)]\s+", "", ln)
        ln = re.sub(r"^[\-\*]\s+", "", ln)
        m = re.match(r"^\[([a-zA-Z0-9_\-]+)\]\s*(.+)$", ln)
        cue_k = ""
        if m:
            cue_k, ln = m.group(1), m.group(2).strip()
        for idx, cl in enumerate(split_cue_into_breathable_clauses(ln)):
            entry: dict[str, Any] = {"text": cl}
            if cue_k:
                entry["cue_key"] = cue_k
                if idx == 0 and not any(x.get("cue_key") == cue_k for x in phrases):
                    entry["section"] = f"Cue · {cue_k}"
            elif pending_sec and idx == 0:
                entry["section"] = pending_sec
                pending_sec = ""
            phrases.append(entry)

    all_cues = list(dict.fromkeys(str(p.get("cue_key")) for p in phrases if p.get("cue_key")))
    if cue_filter:
        phrases = [p for p in phrases if p.get("cue_key") == cue_filter]
    guess_lang = lang or ("ru" if re.search(r"[а-яА-ЯёЁ]", "\n".join(raw_lines)) else "en")
    return (
        {
            "id": re.sub(r"[^a-zA-Z0-9_\-]", "_", f"{target.stem}_{guess_lang}"),
            "script_kind": "text_file",
            "rel_path": rel_path,
            "folder": str(folder),
            "is_agvs_project": False,
            "cue_filter": cue_filter,
            "all_cues": all_cues,
            "avail_langs": [guess_lang],
            "title": target.name,
            "subtitle": str(target),
            "lang": guess_lang,
            "voice": voice,
            "phrases": phrases,
        },
        {},
    )


def save_edited_script(
    folder: Path,
    rel_path: str,
    script_kind: str,
    lang: str,
    title: str,
    phrases: list[dict[str, Any]],
    cue_filter: str = "",
) -> str:
    """Persists edited phrases back into `<folder>/<rel_path>` (creating new scripts inside `<folder>` when needed)."""
    folder = folder.expanduser().resolve()
    target = (folder / rel_path).resolve()
    if not str(target).startswith(str(folder)):
        raise ValueError("Script path must remain inside active folder.")
    target.parent.mkdir(parents=True, exist_ok=True)

    if script_kind == "narration_json" or target.name == "narration_scripts.json":
        data: dict[str, Any] = {}
        if target.exists():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data.setdefault("default_style", "")
        data.setdefault("cue_styles", {})
        data.setdefault("tts_phonetics", {})

        grouped: dict[str, list[str]] = {}
        auto_idx = 1
        last_ck = cue_filter or ""
        for ph in phrases:
            txt = str(ph.get("text") or "").strip()
            if not txt:
                continue
            ck = str(ph.get("cue_key") or "").strip()
            if not ck:
                if last_ck and not ph.get("section"):
                    ck = last_ck
                else:
                    ck = f"cue{auto_idx:02d}"
                    auto_idx += 1
            last_ck = ck
            grouped.setdefault(ck, []).append(txt)

        rebuilt = {
            ck: re.sub(r"\s+—\s+", "—", " ".join(lines))
            for ck, lines in grouped.items()
        }
        if cue_filter and isinstance(data.get(lang), dict):
            merged = dict(data[lang])
            merged.update(rebuilt)
            data[lang] = merged
        else:
            data[lang] = rebuilt
        target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(target.relative_to(folder))

    if script_kind == "deck_json" or target.suffix.lower() == ".json":
        existing: dict[str, Any] = {}
        if target.exists():
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except Exception:
                existing = {}
        existing.update(
            {
                "id": existing.get("id") or target.stem,
                "title": title or existing.get("title") or target.stem,
                "lang": lang,
                "phrases": phrases,
            }
        )
        target.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(target.relative_to(folder))

    # Plain Markdown / text script
    out_lines: list[str] = []
    for ph in phrases:
        if ph.get("section") and not str(ph["section"]).startswith("Cue · "):
            out_lines.append(f"## {ph['section']}")
        prefix = f"[{ph['cue_key']}] " if ph.get("cue_key") else ""
        out_lines.append(f"{prefix}{ph['text']}")
    target.write_text("\n\n".join(out_lines) + "\n", encoding="utf-8")
    return str(target.relative_to(folder))


def _synthesize_single_phrase_tts(
    text: str,
    out_wav: Path,
    voice_name: str,
    lang: str,
    style: str,
    custom_phonetics: Optional[dict[str, str]],
    api_key: str,
    tlocal: threading.local,
) -> None:
    spoken_text = text
    if custom_phonetics:
        for src_w, phon_w in custom_phonetics.items():
            if src_w in spoken_text:
                spoken_text = spoken_text.replace(src_w, phon_w)

    # Use agvs_core.voice_profile.synthesize_narration when available (includes vocal-fry tail retry guard)
    try:
        from agvs_core.config import get_tts_cache_dir
        from agvs_core.voice_profile import synthesize_narration
        from google import genai
        from google.genai.types import HttpRetryOptions

        if not hasattr(tlocal, "client"):
            tlocal.client = genai.Client(
                api_key=api_key,
                http_options={
                    "api_version": "v1beta",
                    "client_args": {"timeout": 45.0},
                    "retry_options": HttpRetryOptions(attempts=1),
                },
            )
        synthesize_narration(
            text=text,
            out_wav=out_wav,
            voice_id=voice_name,
            client=tlocal.client,
            lang="ru" if lang == "ua" else lang,
            style=style,
            custom_phonetics=custom_phonetics,
            cache_dir=get_tts_cache_dir(),
        )
        return
    except ImportError:
        pass

    # Standalone Google GenAI Interactions v1beta TTS synthesis
    from google import genai
    from google.genai.types import HttpRetryOptions

    if not hasattr(tlocal, "client"):
        tlocal.client = genai.Client(
            api_key=api_key,
            http_options={
                "api_version": "v1beta",
                "client_args": {"timeout": 45.0},
                "retry_options": HttpRetryOptions(attempts=1),
            },
        )
    interaction = tlocal.client.interactions.create(
        model="gemini-3.8-flash-tts",
        input=spoken_text,
        response_modalities=["AUDIO"],
        generation_config={
            "speech_config": {
                "language": "ru-RU" if lang in ("ru", "ua") else "en-US",
                "voice": voice_name,
                "speech_metadata": {"style": style},
            }
        },
    )
    import base64 as _b64

    for output in interaction.outputs:
        if getattr(output, "type", "") == "audio" and getattr(output, "data", None):
            pcm_Or_wav = _b64.b64decode(output.data)
            if pcm_Or_wav[:4] == b"RIFF":
                out_wav.write_bytes(pcm_Or_wav)
            else:
                with wave.open(str(out_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(SAMPLE_RATE)
                    wf.writeframes(pcm_Or_wav)
            return
    raise RuntimeError("Gemini TTS returned no audio output.")


def make_soft_tick_pcm(duration_s: float, tick_times: list[tuple[float, float]]) -> bytes:
    n_samples = int(round(duration_s * SAMPLE_RATE))
    buf = [0] * n_samples
    for t_start, freq_hz in tick_times:
        s0 = int(round(t_start * SAMPLE_RATE))
        tick_len = int(0.065 * SAMPLE_RATE)
        for i in range(tick_len):
            idx = s0 + i
            if 0 <= idx < n_samples:
                env = math.exp(-i / (0.016 * SAMPLE_RATE)) * math.sin(math.pi * min(1.0, i / 120.0) / 2.0)
                val = int(4800 * env * math.sin(2.0 * math.pi * freq_hz * (i / SAMPLE_RATE)))
                buf[idx] = max(-32767, min(32767, buf[idx] + val))
    return struct.pack(f"<{n_samples}h", *buf)


def normalize_phrase_wav(raw_wav: Path, norm_wav: Path, ffmpeg_bin: str) -> list[int]:
    af_chain = f"{get_dry_core_filter()},loudnorm=I=-16.0:TP=-1.5:LRA=9.0"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            str(raw_wav),
            "-af",
            af_chain,
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(norm_wav),
        ],
        check=True,
        capture_output=True,
    )
    with wave.open(str(norm_wav), "rb") as wf:
        raw_bytes = wf.readframes(wf.getnframes())
    n = len(raw_bytes) // 2
    samples = list(struct.unpack(f"<{n}h", raw_bytes))
    thresh = 160
    first = 0
    while first < n and abs(samples[first]) < thresh:
        first += 1
    last = n - 1
    while last > first and abs(samples[last]) < thresh:
        last -= 1
    i0 = max(0, first - int(0.035 * SAMPLE_RATE))
    i1 = min(n, last + int(0.095 * SAMPLE_RATE))
    return samples[i0:i1] if i1 > i0 else samples


def compute_word_timings(display_text: str, phrase_start_s: float, phrase_dur_s: float) -> list[dict[str, Any]]:
    words = display_text.strip().split()
    if not words:
        return []
    weights = []
    for w in words:
        clean = re.sub(r"[^\wа-яёА-ЯЁіїєґІЇЄҐ]", "", w)
        vowels = len(re.findall(r"[aeiouyAEIOUYаеёиоуыэюяАЕЁИОУЫЭЮЯіїєІЇЄ]+", clean))
        base = max(1.0, vowels * 1.15 + len(clean) * 0.18)
        if any(p in w for p in (",", "—", "–", ":", ";")):
            base += 0.75
        elif any(p in w for p in (".", "!", "?")):
            base += 0.55
        weights.append(base)
    total_w = sum(weights) or 1.0
    cursor = phrase_start_s
    effective_dur = max(0.2, phrase_dur_s - 0.06)
    out = []
    for w, wt in zip(words, weights):
        wdur = effective_dur * (wt / total_w)
        out.append({"w": w, "s": round(cursor, 3), "e": round(cursor + wdur, 3)})
        cursor += wdur
    return out


def synthesize_deck_guide(
    folder: Path,
    deck: dict[str, Any],
    custom_phonetics: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """Synthesizes a timed Karaoke guide (.m4a + .manifest.json) inside `<folder>/guides/`."""
    folder = folder.expanduser().resolve()
    guides_dir = get_folder_guides_dir(folder)
    guides_dir.mkdir(parents=True, exist_ok=True)
    PHRASE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    ffmpeg_bin = find_ffmpeg()
    voice_name = deck.get("voice") if deck.get("voice") in COACH_VOICES else "Charon"
    lang = str(deck.get("lang") or "en").lower()
    v_meta = COACH_VOICES[voice_name]
    style_str = v_meta["style_ru"] if lang in ("ru", "ua") else v_meta["style_en"]

    phrases_in = [p for p in deck.get("phrases", []) if str(p.get("text", "")).strip()]
    if not phrases_in:
        raise ValueError("Selected script has no non-empty spoken lines.")

    # Fast manifest cache check: skip WAV concatenation + AAC encode if deck content hash matches!
    deck_content_sig = hashlib.sha256(
        json.dumps(
            {
                "v": 3,
                "voice": voice_name,
                "lang": lang,
                "style": style_str,
                "phon": custom_phonetics or {},
                "phrases": phrases_in,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()[:20]

    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(deck["id"]))
    out_m4a = guides_dir / f"{safe_id}_{voice_name}.m4a"
    manifest_path = guides_dir / f"{safe_id}_{voice_name}.manifest.json"
    if out_m4a.exists() and manifest_path.exists():
        try:
            cached_m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if cached_m.get("content_sig") == deck_content_sig:
                mtime_tag = int(out_m4a.stat().st_mtime * 1000)
                cached_m["audio_url"] = (
                    f"/api/file?folder={urllib.parse.quote(str(folder), safe='')}"
                    f"&sub={urllib.parse.quote('guides/' + out_m4a.name, safe='')}&v={mtime_tag}"
                )
                return cached_m
        except Exception:
            pass

    api_key: Optional[str] = None
    tlocal = threading.local()

    def _synth_one(idx_and_ph: tuple[int, dict[str, Any]]) -> tuple[int, list[int]]:
        nonlocal api_key
        p_idx, ph = idx_and_ph
        txt = str(ph["text"]).strip()
        ph_hash = hashlib.sha256(
            json.dumps(
                {"v": 2, "voice": voice_name, "lang": lang, "style": style_str, "text": txt, "phon": custom_phonetics or {}},
                sort_keys=True,
                ensure_ascii=False,
            ).encode("utf-8")
        ).hexdigest()[:24]
        norm_wav = PHRASE_CACHE_DIR / f"{ph_hash}_norm.wav"
        if norm_wav.exists() and norm_wav.stat().st_size > 1024:
            with wave.open(str(norm_wav), "rb") as wf:
                rb = wf.readframes(wf.getnframes())
            n = len(rb) // 2
            samples = list(struct.unpack(f"<{n}h", rb))
        else:
            if api_key is None:
                api_key = ensure_api_key(folder)
            raw_wav = PHRASE_CACHE_DIR / f"{ph_hash}_raw.wav"
            _synthesize_single_phrase_tts(
                text=txt,
                out_wav=raw_wav,
                voice_name=voice_name,
                lang=lang,
                style=style_str,
                custom_phonetics=custom_phonetics,
                api_key=api_key,
                tlocal=tlocal,
            )
            samples = normalize_phrase_wav(raw_wav, norm_wav, ffmpeg_bin)
            with wave.open(str(norm_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
            raw_wav.unlink(missing_ok=True)
        return (p_idx, samples)

    results: dict[int, list[int]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for p_idx, samples in pool.map(_synth_one, enumerate(phrases_in)):
            results[p_idx] = samples

    pcm_chunks: list[bytes] = [make_soft_tick_pcm(LEAD_IN_S, [(0.2, 523.25), (1.2, 523.25), (2.15, 659.25)])]
    cursor_samples = int(round(LEAD_IN_S * SAMPLE_RATE))
    phrase_entries: list[dict[str, Any]] = []
    n_ph = len(phrases_in)

    for p_idx, ph in enumerate(phrases_in):
        samples = results[p_idx]
        start_s = cursor_samples / SAMPLE_RATE
        dur_s = len(samples) / SAMPLE_RATE
        end_s = start_s + dur_s
        pcm_chunks.append(struct.pack(f"<{len(samples)}h", *samples))
        cursor_samples += len(samples)

        default_p = PAUSE_NORMAL_S if p_idx < n_ph - 1 else TAIL_PAD_S
        pause_s = float(ph.get("pause_after_s") or default_p)
        pause_samples = int(round(pause_s * SAMPLE_RATE))
        pcm_chunks.append(b"\x00\x00" * pause_samples)
        cursor_samples += pause_samples

        disp = str(ph.get("display") or ph["text"]).strip()
        phrase_entries.append(
            {
                "idx": p_idx + 1,
                "cue_key": ph.get("cue_key") or "",
                "section": ph.get("section") or "",
                "text": disp,
                "start_s": round(start_s, 3),
                "end_s": round(end_s, 3),
                "next_start_s": round(cursor_samples / SAMPLE_RATE, 3) if p_idx < n_ph - 1 else None,
                "pause_s": round(pause_s, 3),
                "words": compute_word_timings(disp, start_s, dur_s),
            }
        )

    total_dur_s = cursor_samples / SAMPLE_RATE
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        tmp_wav = Path(tf.name)
    try:
        with wave.open(str(tmp_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(b"".join(pcm_chunks))
        subprocess.run(
            [ffmpeg_bin, "-y", "-i", str(tmp_wav), "-c:a", "aac", "-b:a", "64k", "-ar", "24000", "-ac", "1", str(out_m4a)],
            check=True,
            capture_output=True,
        )
    finally:
        tmp_wav.unlink(missing_ok=True)

    mtime_tag = int(out_m4a.stat().st_mtime * 1000)
    rec_dir = get_folder_recordings_dir(folder, str(deck.get("script_kind") or "narration_json"))
    manifest = {
        "id": deck["id"],
        "content_sig": deck_content_sig,
        "folder": str(folder),
        "rel_path": deck.get("rel_path", ""),
        "script_kind": deck.get("script_kind", ""),
        "is_agvs_project": bool(deck.get("is_agvs_project")),
        "recordings_dir": str(rec_dir),
        "cue_filter": deck.get("cue_filter", ""),
        "all_cues": deck.get("all_cues", []),
        "avail_langs": deck.get("avail_langs", [lang]),
        "title": deck.get("title") or deck["id"],
        "subtitle": deck.get("subtitle") or str(folder),
        "lang": lang,
        "voice": voice_name,
        "filename": out_m4a.name,
        "duration_s": round(total_dur_s, 2),
        "lead_in_s": LEAD_IN_S,
        "audio_url": (
            f"/api/file?folder={urllib.parse.quote(str(folder), safe='')}"
            f"&sub={urllib.parse.quote('guides/' + out_m4a.name, safe='')}&v={mtime_tag}"
        ),
        "phrases": phrase_entries,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


def _choose_dji_channel_pan_filter(wav_path: Path) -> str:
    """Picks unity-gain active channel (`c0` or `c1`) when single-TX USB wireless mic leaves one channel silent."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getnchannels() != 2 or wf.getsampwidth() != 2:
                return ""
            frames = wf.readframes(min(wf.getnframes(), wf.getframerate() * 15))
        n = len(frames) // 2
        if n < 200:
            return ""
        vals = struct.unpack(f"<{n}h", frames)
        l_rms = math.sqrt(sum(v * v for v in vals[0::2]) / max(1, n // 2))
        r_rms = math.sqrt(sum(v * v for v in vals[1::2]) / max(1, n // 2))
        if r_rms > 25.0 and l_rms < r_rms * 0.08:
            return "pan=mono|c0=c1,"
        if l_rms > 25.0 and r_rms < l_rms * 0.08:
            return "pan=mono|c0=c0,"
    except Exception:
        pass
    return ""


# Transparent acoustic vocal conditioning for REAL 48 kHz human condenser mic takes
# (No 9.2 kHz TTS lowpass, no FFT spectral gating, and NO embedded single-pass loudnorm!)
HUMAN_VO_CLEAN_EQ_CHAIN = (
    "highpass=f=80,"
    "equalizer=f=220:width_type=q:w=1.4:g=-1.5,"
    "acompressor=threshold=-19dB:ratio=1.75:attack=18:release=220:makeup=1.0dB"
)


def _measure_raw_wav_peak_and_clips(wav_path: Path) -> tuple[float, int]:
    """Measures raw input peak dBFS and hard-clipped sample count (>= 32760) on 16-bit PCM WAV."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getsampwidth() != 2:
                return (-12.0, 0)
            raw = wf.readframes(wf.getnframes())
        n = len(raw) // 2
        if n == 0:
            return (-99.0, 0)
        samples = struct.unpack(f"<{n}h", raw)
        max_abs = 0
        clipped = 0
        for s in samples:
            a = abs(s)
            if a > max_abs:
                max_abs = a
            if a >= 32760:
                clipped += 1
        if max_abs == 0:
            return (-99.0, 0)
        return (round(20.0 * math.log10(max_abs / 32767.0), 1), clipped)
    except Exception:
        return (-12.0, 0)


def _two_pass_human_loudnorm_wav(
    ffmpeg_bin: str,
    src_wav: Path,
    dest_wav: Path,
    pre_filter: str,
    ss_args: list[str],
    t_args: Optional[list[str]] = None,
) -> None:
    """
    True 2-pass PURE LINEAR EBU R128 vocal mastering (target -16.5 LUFS, -1.5 dBTP ceiling).
    Pass 1 uses `loudnorm` strictly as an R128 loudness meter; Pass 2 applies pure linear
    `volume=<gain>dB` + transparent 5ms `alimiter` ceiling — preventing FFmpeg `loudnorm`
    from ever silently falling back out of `linear=true` into its pumping dynamic AGC!
    """
    t_part = t_args or []
    pass1_af = f"{pre_filter},loudnorm=I=-16.5:TP=-1.5:LRA=12.0:print_format=json"
    p1 = subprocess.run(
        [ffmpeg_bin, "-hide_banner", *ss_args, *t_part, "-i", str(src_wav), "-af", pass1_af, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    gain_db = 0.0
    m = re.search(r"\{\s*\"input_i\"\s*:[\s\S]*?\}", p1.stderr or "")
    if m:
        try:
            stats = json.loads(m.group(0))
            in_i = float(stats["input_i"])
            in_tp = float(stats["input_tp"])
            if math.isfinite(in_i) and in_i > -70.0:
                desired_gain = -16.5 - in_i
                # Cap linear boost so average peaks don't slam hard into the -1.5 dBTP safety limiter (max +3 dB gentle peak catch)
                max_clean_gain = (-1.5 - in_tp) + 2.5 if math.isfinite(in_tp) else desired_gain
                gain_db = max(-18.0, min(20.0, desired_gain, max_clean_gain))
        except Exception:
            gain_db = 0.0

    pass2_af = (
        f"{pre_filter},"
        f"volume={gain_db:.2f}dB,"
        f"alimiter=limit=0.841:attack=5:release=65:level=false"
    )
    r2 = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-y",
            *ss_args,
            *t_part,
            "-i",
            str(src_wav),
            "-af",
            pass2_af,
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            "-metadata",
            "comment=agvs_studio_dry=1;agvs_human_vo=1",
            str(dest_wav),
        ],
        capture_output=True,
    )
    if r2.returncode != 0 or not dest_wav.exists() or dest_wav.stat().st_size < 1024:
        subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-y",
                "-i",
                str(src_wav),
                "-af",
                pass2_af,
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                "-metadata",
                "comment=agvs_studio_dry=1;agvs_human_vo=1",
                str(dest_wav),
            ],
            check=True,
            capture_output=True,
        )
    try:
        dest_wav.with_suffix(dest_wav.suffix + ".studio_dry").write_text("agvs_human_vo=1\n", encoding="utf-8")
    except OSError:
        pass


def _sync_cue_to_agvs_build_cache(folder: Path, lang: str, cue_key: str, src_wav: Path) -> Optional[str]:
    try:
        from agvs_core.config import resolve_project_scratch_file

        dest_scr = resolve_project_scratch_file(folder, f"voiceover_{lang}_{cue_key}.wav", for_write=True)
        dest_scr.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_wav, dest_scr)
        dest_scr.with_suffix(dest_scr.suffix + ".studio_dry").write_text("agvs_human_vo=1\n", encoding="utf-8")
        # Invalidate stale *_paced.wav so next AGVS build re-paces from human voice!
        paced_scr = resolve_project_scratch_file(folder, f"voiceover_{lang}_{cue_key}_paced.wav", for_write=False)
        if paced_scr.exists():
            paced_scr.unlink(missing_ok=True)
        return str(dest_scr)
    except Exception:
        return None


def master_take_into_folder(
    raw_wav: Path,
    folder: Path,
    *,
    script_kind: str,
    target_stem: str,
    lang: str = "en",
    cue_key: str = "",
    cue_windows: Optional[list[dict[str, Any]]] = None,
    playback_rate: float = 1.0,
    trim_countdown_s: float = 2.65,
    sync_agvs_build: bool = True,
    audio_play_offset_s: float = 0.0,
) -> dict[str, Any]:
    """
    Masters raw 48 kHz recording to -16.0 LUFS directly inside `<folder>/human_vo/` or `<folder>/recordings/`,
    auto-slicing per-cue `voiceover_<lang>_<cue_key>.wav` files when cues are present!
    """
    folder = folder.expanduser().resolve()
    out_dir = get_folder_recordings_dir(folder, script_kind)
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_ffmpeg()

    raw_dur_s = 0.0
    try:
        with wave.open(str(raw_wav), "rb") as wf:
            raw_dur_s = wf.getnframes() / float(wf.getframerate() or 48000)
    except Exception:
        raw_dur_s = 0.0

    raw_peak_db, raw_clipped_samples = _measure_raw_wav_peak_and_clips(raw_wav)
    pan_prefix = _choose_dji_channel_pan_filter(raw_wav)
    rate = max(0.5, min(1.5, float(playback_rate or 1.0)))
    eff_trim = (trim_countdown_s / rate) if trim_countdown_s > 0 else 0.0

    is_single_cue = bool(cue_key) and not cue_key.startswith("from:")
    if is_single_cue:
        safe_stem = f"voiceover_{lang}_{re.sub(r'[^a-zA-Z0-9_-]', '_', cue_key)}"
        out_wav = out_dir / f"{safe_stem}.wav"
        out_m4a = out_dir / f"{safe_stem}.m4a"
    else:
        ts_tag = time.strftime("%Y%m%d_%H%M%S")
        clean_base = re.sub(r"[^a-zA-Z0-9_\-]", "_", target_stem)
        out_wav = out_dir / f"{clean_base}_{ts_tag}_Mastered_16LUFS.wav"
        out_m4a = out_dir / f"{clean_base}_{ts_tag}_Mastered_16LUFS.m4a"

    pre_full = (
        f"{pan_prefix}"
        f"silenceremove=start_periods=1:start_silence=0.08:start_threshold=-46dB,"
        f"{HUMAN_VO_CLEAN_EQ_CHAIN}"
    )
    ss_args = ["-ss", f"{eff_trim:.2f}"] if (eff_trim > 0 and raw_dur_s > eff_trim + 0.5) else []
    _two_pass_human_loudnorm_wav(ffmpeg_bin, raw_wav, out_wav, pre_full, ss_args)

    subprocess.run(
        [ffmpeg_bin, "-y", "-i", str(out_wav), "-c:a", "aac", "-b:a", "192k", str(out_m4a)],
        check=True,
        capture_output=True,
    )

    is_agvs = is_agvs_project_folder(folder)
    sliced_cues: list[str] = []
    agvs_synced: list[str] = []

    if is_single_cue:
        sliced_cues.append(out_wav.name)
        if is_agvs and sync_agvs_build:
            scr = _sync_cue_to_agvs_build_cache(folder, lang, cue_key, out_wav)
            if scr:
                agvs_synced.append(scr)
    elif cue_windows:
        # IMPORTANT: Never use positive `stop_periods=1` directly (which truncates at the first 0.14s word pause!).
        # Use `start_periods=1` + `areverse,start_periods=1,areverse` to trim ONLY leading and trailing dead air!
        pre_cue = (
            f"{pan_prefix}"
            f"silenceremove=start_periods=1:start_silence=0.06:start_threshold=-44dB,"
            f"areverse,"
            f"silenceremove=start_periods=1:start_silence=0.14:start_threshold=-44dB,"
            f"areverse,"
            f"{HUMAN_VO_CLEAN_EQ_CHAIN}"
        )
        for idx_cw, cw in enumerate(cue_windows):
            ck = str(cw.get("cue_key") or "").strip()
            if not ck:
                continue
            w_start = max(0.0, audio_play_offset_s + (float(cw["start_s"]) / rate) - 0.32)
            expected_end = audio_play_offset_s + (float(cw["end_s"]) / rate)
            next_cw = cue_windows[idx_cw + 1] if idx_cw + 1 < len(cue_windows) else None
            if next_cw:
                gap_mid = 0.5 * (float(cw["end_s"]) + float(next_cw["start_s"]))
                w_end = audio_play_offset_s + (gap_mid / rate) + 0.12
            else:
                w_end = expected_end + 0.65
            # Skip cues that weren't completed before the user clicked Stop!
            if raw_dur_s > 0 and raw_dur_s < expected_end - 0.9 and len(cue_windows) > 1:
                continue
            cue_dur = max(0.5, min(raw_dur_s - w_start if raw_dur_s > w_start else (w_end - w_start), w_end - w_start))
            cue_wav = out_dir / f"voiceover_{lang}_{ck}.wav"
            try:
                _two_pass_human_loudnorm_wav(
                    ffmpeg_bin,
                    raw_wav,
                    cue_wav,
                    pre_cue,
                    ["-ss", f"{w_start:.3f}"],
                    ["-t", f"{cue_dur:.3f}"],
                )
            except Exception:
                continue
            if cue_wav.exists() and cue_wav.stat().st_size > 4096:
                sliced_cues.append(cue_wav.name)
                if is_agvs and sync_agvs_build:
                    scr = _sync_cue_to_agvs_build_cache(folder, lang, ck, cue_wav)
                    if scr:
                        agvs_synced.append(scr)
            elif cue_wav.exists():
                cue_wav.unlink(missing_ok=True)

    rel_sub_m4a = str(out_m4a.relative_to(folder))
    rel_sub_wav = str(out_wav.relative_to(folder))
    mtime_tag = int(out_m4a.stat().st_mtime * 1000)
    q_folder = urllib.parse.quote(str(folder), safe="")
    return {
        "output_dir": str(out_dir),
        "wav_path": str(out_wav),
        "m4a_path": str(out_m4a),
        "download_url": f"/api/file?folder={q_folder}&sub={urllib.parse.quote(rel_sub_m4a, safe='')}&v={mtime_tag}",
        "wav_url": f"/api/file?folder={q_folder}&sub={urllib.parse.quote(rel_sub_wav, safe='')}&v={mtime_tag}",
        "sliced_cue_count": len(sliced_cues),
        "agvs_synced_count": len(agvs_synced),
        "raw_peak_db": raw_peak_db,
        "raw_clipped_samples": raw_clipped_samples,
    }


def _probe_wav_or_m4a_duration_s(p: Path) -> Optional[float]:
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as wf:
                return round(wf.getnframes() / float(wf.getframerate() or 48000), 1)
        except Exception:
            pass
    sib_wav = p.with_suffix(".wav")
    if sib_wav.exists():
        try:
            with wave.open(str(sib_wav), "rb") as wf:
                return round(wf.getnframes() / float(wf.getframerate() or 48000), 1)
        except Exception:
            pass
    return None


def list_folder_saved_takes(folder: Path) -> list[dict[str, Any]]:
    """Lists all recorded full .m4a takes (pinned first) + per-cue .wav stems (ordered cue01..cueN) inside `<folder>`."""
    folder = folder.expanduser().resolve()
    takes: list[dict[str, Any]] = []
    candidate_dirs = [folder / "human_vo", folder / "recordings", folder / "my_recordings"]
    full_takes: list[Path] = []
    cue_takes: list[Path] = []
    for d in candidate_dirs:
        if d.is_dir():
            for mp in d.glob("*.m4a"):
                if mp.name.startswith("voiceover_"):
                    cue_takes.append(mp)
                else:
                    full_takes.append(mp)
            for wp in d.glob("voiceover_*.wav"):
                if not wp.with_suffix(".m4a").exists():
                    cue_takes.append(wp)

    full_takes.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    cue_takes.sort(key=lambda p: p.name)
    files_found = full_takes + cue_takes
    q_folder = urllib.parse.quote(str(folder), safe="")
    for p in files_found:
        st = p.stat()
        rel = str(p.relative_to(folder))
        sib_wav = p.with_suffix(".wav")
        wav_rel = str(sib_wav.relative_to(folder)) if sib_wav.exists() else ""
        dur_s = _probe_wav_or_m4a_duration_s(p)
        takes.append(
            {
                "filename": p.name,
                "rel_path": rel,
                "kind": "cue" if p.name.startswith("voiceover_") else "full",
                "duration_s": dur_s,
                "url": f"/api/file?folder={q_folder}&sub={urllib.parse.quote(rel, safe='')}&v={int(st.st_mtime)}",
                "wav_url": f"/api/file?folder={q_folder}&sub={urllib.parse.quote(wav_rel, safe='')}&v={int(st.st_mtime)}" if wav_rel else "",
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
            }
        )
    return takes
