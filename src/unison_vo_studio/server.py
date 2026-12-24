"""
HTTP server and polished universal Folder-Centric Web UI for Unison VO Studio.
Zero hardcoded domain scripts — adapts dynamically to whatever folder is opened.
"""

from __future__ import annotations

import http.server
import json
import re
import socketserver
import subprocess
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from unison_vo_studio.core_audio import (
    DirectAVFoundationRecorder,
    MacCoreAudioBridge,
    choose_macos_folder_dialog,
    probe_mic_level,
)
from unison_vo_studio.engine import (
    COACH_VOICES,
    discover_folder_scripts,
    find_ffmpeg,
    get_folder_guides_dir,
    get_folder_recordings_dir,
    is_agvs_project_folder,
    list_catalog_folders,
    list_folder_saved_takes,
    load_script_as_deck,
    load_studio_state,
    master_take_into_folder,
    record_recent_folder,
    save_edited_script,
    synthesize_deck_guide,
)

CORE_AUDIO = MacCoreAudioBridge()
RECORDER = DirectAVFoundationRecorder(find_ffmpeg)
INITIAL_FOLDER_OVERRIDE: Optional[Path] = None


def build_folder_context(folder: Path) -> dict[str, Any]:
    folder = folder.expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    st = record_recent_folder(folder)
    scripts = discover_folder_scripts(folder)
    is_agvs = is_agvs_project_folder(folder)
    first_kind = scripts[0]["kind"] if scripts else ("narration_json" if is_agvs else "deck_json")
    out_dir = get_folder_recordings_dir(folder, first_kind)
    return {
        "folder": str(folder),
        "folder_name": folder.name,
        "is_agvs_project": is_agvs,
        "recordings_dir": str(out_dir),
        "scripts": scripts,
        "takes": list_folder_saved_takes(folder),
        "recent_folders": st.get("recent_folders", []),
        "catalog_folders": list_catalog_folders(st),
    }


STUDIO_UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Unison VO Studio — Universal Diction &amp; Voice-Over Karaoke Booth</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    :root { color-scheme: dark light; }
    body {
      background: #0b1120;
      color: #f1f5f9;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif;
    }
    .card-surface { background: #162033; border-color: #293548; }
    .phrase-card { transition: all 0.18s ease; }
    .word-token { transition: background-color 0.07s ease, color 0.07s ease; border-radius: 0.3rem; padding: 0.04rem 0.18rem; }
    .word-active { background-color: #38bdf8; color: #082f49; font-weight: 700; }
    .word-spoken { color: #f8fafc; }
    .word-upcoming { color: #94a3b8; }
  </style>
</head>
<body class="m-0 p-3 sm:p-5 antialiased">
  <div class="max-w-5xl mx-auto space-y-4">
    <!-- Top Universal Control Deck -->
    <div class="card-surface border rounded-2xl p-4 sm:p-5 space-y-3.5 shadow-xl">
      <!-- Title & Script Authoring Actions -->
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex items-center gap-2">
            <span class="text-xs font-bold uppercase tracking-widest text-sky-400">
              Unison VO Studio · Universal Diction &amp; Voice-Over Booth
            </span>
            <span id="projectTypeBadge" class="px-2 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider bg-slate-800 text-slate-300 border border-slate-700">
              Workspace
            </span>
          </div>
          <h1 id="headerFolderTitle" class="text-xl sm:text-2xl font-bold mt-0.5 text-white">
            Voice-Over &amp; Diction Karaoke Studio
          </h1>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button id="toggleEditBtn" class="px-3.5 py-2 rounded-xl text-xs font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40 hover:bg-amber-500/30">
            ✎ Edit Script
          </button>
          <button id="newScriptBtn" class="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-700 text-slate-200 hover:bg-slate-600">
            + New Script
          </button>
          <a id="downloadGuideBtn" href="#" download class="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-800 border border-slate-600 text-slate-200 hover:bg-slate-700">
            ⬇ Guide .m4a
          </a>
        </div>
      </div>

      <!-- Row 1: Universal Folder Navigator ("Whatever folder I navigate to — save results right there") -->
      <div class="grid grid-cols-1 md:grid-cols-12 gap-2 pt-3 border-t border-slate-700/80 items-center">
        <div class="md:col-span-8 min-w-0 flex items-center gap-2">
          <span class="text-xs font-bold uppercase tracking-wider text-amber-300 whitespace-nowrap">📂 Folder:</span>
          <select id="folderSelect" class="w-0 min-w-0 flex-1 truncate text-xs font-mono rounded-lg bg-slate-950 border border-slate-700 text-slate-100 px-2.5 py-2 focus:border-amber-400"></select>
        </div>
        <div class="md:col-span-4 flex items-center justify-end gap-1.5">
          <button id="browseFolderBtn" class="px-3 py-2 rounded-lg text-xs font-bold bg-amber-500/20 text-amber-200 border border-amber-500/40 hover:bg-amber-500/30 whitespace-nowrap">
            📂 Browse Folder...
          </button>
          <button id="openFinderBtn" title="Reveal this folder's saved recordings directly in macOS Finder" class="px-3 py-2 rounded-lg text-xs font-semibold bg-slate-800 text-slate-200 border border-slate-600 hover:bg-slate-700 whitespace-nowrap">
            📁 Reveal Output
          </button>
        </div>
      </div>

      <!-- Dynamic Quick-Switch Pills (Only rendered when active folder contains multiple script files) -->
      <div id="scriptPillsRow" class="hidden flex-wrap items-center gap-1.5 pt-0.5"></div>

      <!-- Row 2: Script File + Language + Cue Scope + Guide Voice -->
      <div class="grid grid-cols-1 md:grid-cols-12 gap-2 items-center">
        <div class="md:col-span-4 min-w-0 flex items-center gap-1.5">
          <span class="text-xs font-semibold text-slate-400 whitespace-nowrap">📄 Script:</span>
          <select id="scriptSelect" class="w-0 min-w-0 flex-1 truncate text-xs rounded-lg bg-slate-900 border border-slate-700 text-slate-100 px-2.5 py-2"></select>
        </div>
        <div class="md:col-span-2 min-w-0">
          <select id="langSelect" class="w-full text-xs rounded-lg bg-slate-900 border border-slate-700 text-slate-100 px-2.5 py-2"></select>
        </div>
        <div class="md:col-span-3 min-w-0">
          <select id="cueSelect" class="w-full truncate text-xs rounded-lg bg-slate-900 border border-slate-700 text-indigo-200 px-2.5 py-2 disabled:opacity-40" disabled>
            <option value="">All Cues / Full Script</option>
          </select>
        </div>
        <div class="md:col-span-3 min-w-0">
          <select id="voiceSelect" title="California Diction Guide Voice" class="w-full truncate text-xs rounded-lg bg-slate-900 border border-slate-700 text-sky-300 font-semibold px-2.5 py-2">
            <option value="Charon">Guide: Charon (CA Crisp)</option>
            <option value="Orus">Guide: Orus (Deep Studio)</option>
            <option value="Puck">Guide: Puck (Upbeat CA)</option>
          </select>
        </div>
      </div>

      <!-- Row 3: Native macOS CoreAudio Output (AirPods) & Input (DJI / USB Mic) Routing -->
      <div class="grid grid-cols-1 md:grid-cols-12 gap-2.5 pt-2.5 border-t border-slate-700/80 items-center bg-slate-900/70 rounded-xl p-2.5">
        <div class="md:col-span-4 min-w-0 flex items-center gap-2">
          <span class="text-xs font-semibold text-sky-300 whitespace-nowrap">🎧 Output:</span>
          <select id="outSelect" class="w-0 min-w-0 flex-1 truncate text-xs rounded-lg bg-slate-950 border border-slate-700 text-emerald-300 font-medium px-2.5 py-1.5"></select>
        </div>
        <div class="md:col-span-5 min-w-0 flex items-center gap-2">
          <span class="text-xs font-semibold text-rose-300 whitespace-nowrap">🎙️ Input:</span>
          <select id="micSelect" class="w-0 min-w-0 flex-1 truncate text-xs rounded-lg bg-slate-950 border border-slate-700 text-emerald-300 font-medium px-2.5 py-1.5"></select>
        </div>
        <div class="md:col-span-3 flex items-center justify-end gap-1.5">
          <button id="lockAudioBtn" title="Auto-lock Output to AirPods Stereo & Input to USB / DJI Wireless Mic" class="px-2.5 py-1.5 rounded-lg text-[11px] font-bold bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 hover:bg-emerald-500/30 whitespace-nowrap">
            🔒 AirPods+Mic
          </button>
          <button id="testMicBtn" title="Sample 0.55s from selected microphone to confirm active transmitter signal" class="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-slate-800 text-slate-200 border border-slate-600 hover:bg-slate-700 whitespace-nowrap">
            Check Mic
          </button>
        </div>
        <div id="audioRouteStatus" class="md:col-span-12 text-[11px] text-emerald-300/90 font-mono px-1 hidden"></div>
      </div>

      <!-- Row 4: Transport Controls (Record = Primary Button so takes are NEVER accidentally dry-run!) -->
      <div class="flex flex-wrap items-center justify-between gap-3 pt-1">
        <div class="flex flex-wrap items-center gap-2">
          <button id="recordBtn" class="px-4 py-2.5 rounded-xl font-bold text-sm bg-rose-500 text-white shadow-lg shadow-rose-950/50 hover:bg-rose-400 disabled:opacity-40">
            ● Record Unison Take (Mic + Guide)
          </button>
          <button id="playPauseBtn" class="px-3.5 py-2.5 rounded-xl font-semibold text-xs bg-slate-800 border border-slate-600 text-sky-300 hover:bg-slate-700 disabled:opacity-40" title="Dry-run rehearsal: plays guide in AirPods WITHOUT recording your microphone">
            🎧 Practice Only (No Mic)
          </button>
          <button id="restartBtn" class="px-3 py-2.5 rounded-xl text-xs font-semibold bg-slate-800 text-slate-300 hover:bg-slate-700">
            ↺ Restart
          </button>
        </div>

        <div class="flex flex-wrap items-center gap-3.5 text-xs">
          <label class="flex items-center gap-1.5 text-sky-300" title="Studio Guide voice volume in AirPods">
            <span>Studio Vol</span>
            <input id="volSlider" type="range" min="0.10" max="1.0" step="0.05" value="0.70" class="w-16 accent-sky-400" />
          </label>
          <label class="flex items-center gap-1.5 text-slate-400">
            <span>Pace</span>
            <input id="speedSlider" type="range" min="0.84" max="1.08" step="0.02" value="0.96" class="w-16 accent-sky-400" />
            <span id="speedLabel" class="font-mono font-bold text-white w-11">0.96×</span>
          </label>
          <label class="flex items-center gap-1.5 px-2 py-1 rounded-lg bg-slate-900 border border-slate-700 text-slate-400 cursor-pointer" title="Bluetooth AirPods add ~130ms wireless buffer delay. For AirPods Pro, leave OFF and use AirPods Transparency Mode (true 0ms acoustic voice + Studio guide). Turn ON only with wired 3.5mm/USB headphones.">
            <input id="liveMonitorChk" type="checkbox" class="accent-emerald-400" />
            <span>Wired Sidetone</span>
          </label>
          <input id="micMonVolSlider" type="range" min="0.2" max="2.4" step="0.1" value="1.1" class="hidden w-14 accent-emerald-400" title="Wired sidetone level" />
          <label id="agvsSyncWrap" class="hidden items-center gap-1.5 text-indigo-300 cursor-pointer" title="Also copy sliced per-cue WAVs straight into AGVS build cache so timeline renders pick up your human voice immediately">
            <input id="agvsSyncChk" type="checkbox" checked class="accent-indigo-400" />
            <span>Sync AGVS</span>
          </label>
          <label class="flex items-center gap-1.5 text-slate-300 cursor-pointer">
            <input id="loopLineChk" type="checkbox" class="accent-sky-400" />
            <span>Loop</span>
          </label>
        </div>
      </div>

      <!-- Explicit Live Save Destination Line -->
      <div id="saveDestLine" class="text-[11px] font-mono text-slate-400 px-1 truncate"></div>

      <!-- Recording Outcome Banner -->
      <div id="recordingBanner" class="hidden rounded-xl bg-emerald-950/80 border border-emerald-500/50 p-3 text-xs text-emerald-100 flex flex-wrap items-center justify-between gap-2"></div>

      <!-- Saved Takes in Active Folder -->
      <details id="savedTakesDrawer" class="hidden rounded-xl bg-slate-900/70 border border-slate-700/80 px-3.5 py-2.5 text-xs">
        <summary id="savedTakesSummary" class="cursor-pointer font-semibold text-emerald-300 select-none">
          🎙️ Saved Takes in This Folder
        </summary>
        <div id="savedTakesList" class="mt-2.5 space-y-2 max-h-60 overflow-y-auto"></div>
      </details>
    </div>

    <!-- Script Editor Drawer -->
    <div id="editorPanel" class="hidden card-surface border-2 border-amber-500/50 rounded-2xl p-4 sm:p-5 space-y-3 shadow-xl">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 class="text-base font-bold text-amber-300">✎ Edit Script in Your Own Words</h2>
          <p class="text-xs text-slate-400">
            One breathable phrase per line (`8–18` words ideal). Lines starting with <code>## Section</code> create headers; <code>[cue_id] </code> tags map directly to <code>narration_scripts.json</code> cues!
          </p>
        </div>
        <div class="flex items-center gap-2">
          <button id="saveSynthBtn" class="px-4 py-2 rounded-xl text-xs font-bold bg-amber-400 text-slate-950 hover:bg-amber-300">
            ✨ Save to Folder &amp; Generate Karaoke
          </button>
          <button id="cancelEditBtn" class="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-700 text-slate-200 hover:bg-slate-600">
            Close
          </button>
        </div>
      </div>
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-2">
        <input id="editRelPathInput" type="text" placeholder="File name in folder (e.g. narration_scripts.json)" class="text-xs font-mono rounded-lg bg-slate-900 border border-slate-700 text-amber-200 px-3 py-2" />
        <input id="editTitleInput" type="text" placeholder="Display Title" class="text-xs rounded-lg bg-slate-900 border border-slate-700 text-white px-3 py-2" />
        <input id="editLangInput" type="text" placeholder="Language code (en, ru, ...)" class="text-xs font-mono rounded-lg bg-slate-900 border border-slate-700 text-white px-3 py-2" />
      </div>
      <textarea id="editScriptArea" rows="14" class="w-full rounded-xl bg-slate-950 border border-slate-700 text-slate-100 p-3.5 text-sm font-mono leading-relaxed focus:outline-none focus:border-amber-400"></textarea>
      <div id="synthStatusMsg" class="text-xs text-amber-300 font-medium"></div>
    </div>

    <!-- Sticky ADR HUD: Always Pinned at Top While Teleprompter Scrolls (Live Mic Level + Stop/Record + Clock + Breath Sweep!) -->
    <div id="stickyStatusCard" class="card-surface border rounded-2xl p-3.5 space-y-2 sticky top-2 z-30 shadow-xl backdrop-blur">
      <div class="flex flex-wrap items-center justify-between gap-2.5 text-xs">
        <span id="statusBadge" class="font-bold uppercase tracking-wider text-sky-400 min-w-0 truncate">
          READY — CLICK RED "RECORD" TO CAPTURE MIC, OR "PRACTICE" FOR DRY RUN
        </span>

        <!-- Always-Visible Pinned Live Mic VU Meter + Hardware Mic Gain Slider + Quick Transport + Clock -->
        <div class="flex flex-wrap items-center gap-2 ml-auto">
          <div class="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-slate-950/90 border border-slate-700" title="Live Microphone Input Level &amp; Hardware CoreAudio Input Gain (stays pinned while text scrolls!)">
            <span class="text-[11px] font-bold text-emerald-300 whitespace-nowrap">🎙️ Mic</span>
            <div class="w-20 sm:w-28 h-3 rounded-full bg-slate-900 border border-slate-700 overflow-hidden">
              <div id="liveVuBar" class="h-full bg-emerald-400 transition-all duration-75" style="width: 0%;"></div>
            </div>
            <span id="liveVuText" class="font-mono text-[11px] font-semibold text-slate-400 w-14 text-right">-inf dB</span>
            <span class="text-slate-600">|</span>
            <span class="text-[10px] text-slate-400 whitespace-nowrap">Gain</span>
            <input id="hwMicGainSlider" type="range" min="0.15" max="1.0" step="0.02" value="1.00" class="w-16 sm:w-20 accent-rose-400" title="macOS Hardware Microphone Input Volume (Calibrated MacBook Air + DJI Mic Mini recipe: 100% here + physical RX dial at +6!)" />
            <span id="hwMicGainLabel" class="font-mono text-[11px] font-bold text-rose-300 w-9 text-right">100%</span>
          </div>

          <button id="stickyRecordBtn" class="px-3 py-1 rounded-lg text-[11px] font-bold bg-rose-500 text-white hover:bg-rose-400 whitespace-nowrap">
            ● Record
          </button>
          <button id="stickyPauseBtn" class="px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-slate-800 border border-slate-600 text-sky-300 hover:bg-slate-700 whitespace-nowrap">
            🎧 Practice
          </button>
          <span id="clockReadout" class="font-mono tabular-nums font-bold px-2.5 py-1 rounded-lg bg-slate-950 border border-slate-700 text-sky-300 whitespace-nowrap">
            00:00 / 00:00
          </span>
          <span id="phraseCounter" class="font-mono text-slate-400 whitespace-nowrap">Phrase 0 / 0</span>
        </div>
      </div>
      <div class="w-full h-2.5 rounded-full bg-slate-900 overflow-hidden">
        <div id="sweepBar" class="h-full bg-sky-400 transition-none" style="width: 0%;"></div>
      </div>
      <div class="flex items-center justify-between gap-2 text-[11px] text-slate-400">
        <span id="trackTitleLine" class="truncate font-medium text-slate-300"></span>
        <span class="hidden sm:inline text-slate-400 whitespace-nowrap">🎯 Mac DJI Recipe: <strong>RX Dial +6</strong> · <strong>Gain 100%</strong> · AirPods <strong>Transparency</strong></span>
      </div>
    </div>

    <!-- Karaoke Teleprompter Cards -->
    <div id="teleprompterList" class="space-y-3 pb-28"></div>
  </div>

  <audio id="guideAudio" preload="auto"></audio>

  <script>
    let folderCtx = null;
    let currentDeck = null;
    let currentManifest = null;
    let loopPhraseIdx = null;
    let rafId = null;
    let lastScrolledIdx = -1;
    let isRecordingMic = false;
    let activeLoadToken = 0;

    const audio = document.getElementById('guideAudio');
    const projectTypeBadge = document.getElementById('projectTypeBadge');
    const headerFolderTitle = document.getElementById('headerFolderTitle');
    const folderSelect = document.getElementById('folderSelect');
    const browseFolderBtn = document.getElementById('browseFolderBtn');
    const openFinderBtn = document.getElementById('openFinderBtn');
    const scriptPillsRow = document.getElementById('scriptPillsRow');
    const scriptSelect = document.getElementById('scriptSelect');
    const langSelect = document.getElementById('langSelect');
    const cueSelect = document.getElementById('cueSelect');
    const voiceSelect = document.getElementById('voiceSelect');
    const outSelect = document.getElementById('outSelect');
    const micSelect = document.getElementById('micSelect');
    const lockAudioBtn = document.getElementById('lockAudioBtn');
    const testMicBtn = document.getElementById('testMicBtn');
    const audioRouteStatus = document.getElementById('audioRouteStatus');
    const recordBtn = document.getElementById('recordBtn');
    const playPauseBtn = document.getElementById('playPauseBtn');
    const stickyRecordBtn = document.getElementById('stickyRecordBtn');
    const stickyPauseBtn = document.getElementById('stickyPauseBtn');
    const restartBtn = document.getElementById('restartBtn');
    const speedSlider = document.getElementById('speedSlider');
    const speedLabel = document.getElementById('speedLabel');
    const volSlider = document.getElementById('volSlider');
    const liveMonitorChk = document.getElementById('liveMonitorChk');
    const micMonVolSlider = document.getElementById('micMonVolSlider');
    const liveVuBar = document.getElementById('liveVuBar');
    const liveVuText = document.getElementById('liveVuText');
    const hwMicGainSlider = document.getElementById('hwMicGainSlider');
    const hwMicGainLabel = document.getElementById('hwMicGainLabel');
    const agvsSyncWrap = document.getElementById('agvsSyncWrap');

    // Low-Latency (5.3ms) WebAudio Live Sidetone Mixer (My Mic -> Both AirPods Ears + Live VU Meter)
    let monCtx = null;
    let monStream = null;
    let monGainNode = null;
    let monAnalyser = null;
    let monVuTimer = null;

    // Real-Time AudioWorklet 48 kHz CoreAudio HAL PCM Recorder
    // Runs on Chrome's dedicated real-time C++ audio thread (100% isolated from main-thread UI scrolling — zero dropped frames!)
    const PCM_WORKLET_SOURCE = `
      class PcmRecorderProcessor extends AudioWorkletProcessor {
        constructor() {
          super();
          this._rec = false;
          this._buf = new Float32Array(4800);
          this._pos = 0;
          this.port.onmessage = (e) => {
            if (e.data === 'start') {
              this._rec = true;
              this._pos = 0;
            } else if (e.data === 'stop') {
              this._rec = false;
              if (this._pos > 0) {
                const tail = this._buf.slice(0, this._pos);
                this.port.postMessage({ type: 'chunk', samples: tail }, [tail.buffer]);
                this._pos = 0;
              }
              this.port.postMessage({ type: 'flushed' });
            }
          };
        }
        process(inputs) {
          if (this._rec && inputs[0] && inputs[0][0]) {
            const ch = inputs[0][0];
            for (let i = 0; i < ch.length; i++) {
              this._buf[this._pos++] = ch[i];
              if (this._pos >= this._buf.length) {
                const out = this._buf;
                this.port.postMessage({ type: 'chunk', samples: out }, [out.buffer]);
                this._buf = new Float32Array(4800);
                this._pos = 0;
              }
            }
          }
          return true;
        }
      }
      registerProcessor('unison-pcm-recorder', PcmRecorderProcessor);
    `;

    let pcmCaptureNode = null;
    let pcmWorkletLoadedCtx = null;
    let pcmFlushResolver = null;
    let pcmChunks = [];
    let pcmSampleRate = 48000;
    let activeRecMeta = null;

    function encodeFloat32ChunksToWavBlob(chunks, sampleRate) {
      let totalSamples = 0;
      for (const c of chunks) totalSamples += c.length;
      const buffer = new ArrayBuffer(44 + totalSamples * 2);
      const view = new DataView(buffer);
      const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
      writeStr(0, 'RIFF');
      view.setUint32(4, 36 + totalSamples * 2, true);
      writeStr(8, 'WAVE');
      writeStr(12, 'fmt ');
      view.setUint32(16, 16, true);
      view.setUint16(20, 1, true); // PCM
      view.setUint16(22, 1, true); // Mono
      view.setUint32(24, sampleRate, true);
      view.setUint32(28, sampleRate * 2, true);
      view.setUint16(32, 2, true);
      view.setUint16(34, 16, true);
      writeStr(36, 'data');
      view.setUint32(40, totalSamples * 2, true);
      let offset = 44;
      for (const c of chunks) {
        for (let i = 0; i < c.length; i++) {
          const s = Math.max(-1, Math.min(1, c[i]));
          view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
          offset += 2;
        }
      }
      return new Blob([buffer], { type: 'audio/wav' });
    }

    let monMonoSourceNode = null;
    let monZeroSinkNode = null;

    let userForcedSpeakerMonitor = false;

    function isHeadphoneOutputSelected() {
      if (userForcedSpeakerMonitor) return true;
      const outTxt = (outSelect.options[outSelect.selectedIndex]?.textContent || '').toLowerCase();
      if (/speaker|samsung|roku|tv|hdmi|display/i.test(outTxt)) return false;
      return /airpods|headphone|earbud|beats|bose|sony|sennheiser|bluetooth/i.test(outTxt);
    }

    function updateMonitorGain() {
      if (!monGainNode || !monCtx) return;
      const wantHear = liveMonitorChk.checked && isHeadphoneOutputSelected();
      const targetGain = wantHear ? parseFloat(micMonVolSlider.value || '1.2') : 0.0;
      monGainNode.gain.setTargetAtTime(targetGain, monCtx.currentTime, 0.015);
    }

    async function startOrRefreshLiveMicMonitor() {
      try {
        if (!navigator.mediaDevices?.getUserMedia) return;
        const targetRaw = selectedInputRawName().toLowerCase();
        const devs = await navigator.mediaDevices.enumerateDevices();
        const audioIns = devs.filter(d => d.kind === 'audioinput');
        let matched = audioIns.find(d => d.label && d.label.toLowerCase().includes(targetRaw) && d.deviceId !== 'default');
        if (!matched && targetRaw.includes('wireless mic')) {
          matched = audioIns.find(d => /wireless mic|dji|2ca3/i.test(d.label) && d.deviceId !== 'default');
        }

        if (monStream) {
          monStream.getTracks().forEach(t => t.stop());
          monStream = null;
        }
        const constraints = {
          audio: {
            ...(matched ? { deviceId: { exact: matched.deviceId } } : {}),
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
            channelCount: { ideal: 2 },
            latency: { ideal: 0 }
          }
        };
        monStream = await navigator.mediaDevices.getUserMedia(constraints);
        if (!monCtx || monCtx.state === 'closed') {
          monCtx = new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
        }
        if (monCtx.state === 'suspended') {
          await monCtx.resume().catch(() => {});
        }

        const src = monCtx.createMediaStreamSource(monStream);
        // Detect active DJI channel dynamically so single-TX gets clean 1.0x unity without doubling stereo noise
        const splitter = monCtx.createChannelSplitter(2);
        const monoSum = monCtx.createGain();
        monoSum.gain.value = 1.0;
        src.connect(splitter);
        splitter.connect(monoSum, 0);
        try { splitter.connect(monoSum, 1); } catch (_) {}
        monMonoSourceNode = monoSum;
        pcmSampleRate = monCtx.sampleRate || 48000;

        // Always-alive 0-gain sink so CoreAudio HAL callback ticks smoothly even when Wired Sidetone is OFF
        monZeroSinkNode = monCtx.createGain();
        monZeroSinkNode.gain.value = 0.0;
        monZeroSinkNode.connect(monCtx.destination);

        if (pcmCaptureNode) {
          try { pcmCaptureNode.disconnect(); } catch (_) {}
          pcmCaptureNode = null;
        }
        if (pcmWorkletLoadedCtx !== monCtx && monCtx.audioWorklet) {
          const blobUrl = URL.createObjectURL(new Blob([PCM_WORKLET_SOURCE], { type: 'application/javascript' }));
          await monCtx.audioWorklet.addModule(blobUrl);
          URL.revokeObjectURL(blobUrl);
          pcmWorkletLoadedCtx = monCtx;
        }
        pcmCaptureNode = new AudioWorkletNode(monCtx, 'unison-pcm-recorder', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          channelCount: 1
        });
        pcmCaptureNode.port.onmessage = (ev) => {
          if (ev.data?.type === 'chunk') {
            pcmChunks.push(ev.data.samples);
          } else if (ev.data?.type === 'flushed' && pcmFlushResolver) {
            const r = pcmFlushResolver;
            pcmFlushResolver = null;
            r();
          }
        };
        monoSum.connect(pcmCaptureNode);
        pcmCaptureNode.connect(monZeroSinkNode);

        const hpFilter = monCtx.createBiquadFilter();
        hpFilter.type = 'highpass';
        hpFilter.frequency.value = 85;

        monAnalyser = monCtx.createAnalyser();
        monAnalyser.fftSize = 1024;
        monGainNode = monCtx.createGain();

        monoSum.connect(hpFilter);
        hpFilter.connect(monAnalyser);
        monAnalyser.connect(monGainNode);
        monGainNode.connect(monCtx.destination);
        updateMonitorGain();

        if (monVuTimer) clearInterval(monVuTimer);
        const timeBuf = new Float32Array(monAnalyser.fftSize);
        let clipHoldUntil = 0;
        monVuTimer = setInterval(() => {
          if (!monAnalyser) return;
          monAnalyser.getFloatTimeDomainData(timeBuf);
          let peak = 0;
          for (let i = 0; i < timeBuf.length; i++) {
            const a = Math.abs(timeBuf[i]);
            if (a > peak) peak = a;
          }
          const now = Date.now();
          if (peak < 0.00003) {
            liveVuBar.style.width = '0%';
            if (now < clipHoldUntil) {
              liveVuText.textContent = 'CLIP! ↓';
              liveVuText.className = 'font-mono text-[11px] font-bold text-rose-400 w-14 text-right';
            } else {
              liveVuText.textContent = isRecordingMic ? '⚠️ SILENT' : '-inf dB';
              liveVuText.className = 'font-mono text-[11px] font-bold w-14 text-right ' + (isRecordingMic ? 'text-rose-300 animate-pulse' : 'text-amber-400');
            }
          } else {
            const db = Math.max(-60, 20 * Math.log10(peak));
            if (db >= -1.2) clipHoldUntil = now + 2500;
            const pct = Math.min(100, Math.max(5, ((db + 55) / 55) * 100));
            liveVuBar.style.width = pct.toFixed(0) + '%';
            const isClip = now < clipHoldUntil;
            liveVuBar.className = 'h-full transition-all duration-75 ' + (isClip ? 'bg-rose-500' : (db > -5 ? 'bg-amber-400' : 'bg-emerald-400'));
            liveVuText.textContent = isClip ? 'CLIP! ↓' : (db.toFixed(0) + ' dB');
            liveVuText.className = 'font-mono text-[11px] font-semibold w-14 text-right ' + (isClip ? 'text-rose-400 font-bold' : (db > -5 ? 'text-amber-300' : 'text-emerald-300'));
          }
        }, 80);
      } catch (e) {
        console.warn('Live mic monitor init note:', e);
      }
    }

    liveMonitorChk.onchange = async () => {
      micMonVolSlider.classList.toggle('hidden', !liveMonitorChk.checked);
      if (monCtx && monCtx.state === 'suspended') await monCtx.resume();
      if (!monStream && liveMonitorChk.checked) {
        await startOrRefreshLiveMicMonitor();
      } else {
        updateMonitorGain();
      }
    };
    micMonVolSlider.oninput = async () => {
      if (monCtx && monCtx.state === 'suspended') await monCtx.resume();
      updateMonitorGain();
    };
    const agvsSyncChk = document.getElementById('agvsSyncChk');
    const loopLineChk = document.getElementById('loopLineChk');
    const clockReadout = document.getElementById('clockReadout');
    const saveDestLine = document.getElementById('saveDestLine');
    const recordingBanner = document.getElementById('recordingBanner');
    const savedTakesDrawer = document.getElementById('savedTakesDrawer');
    const savedTakesSummary = document.getElementById('savedTakesSummary');
    const savedTakesList = document.getElementById('savedTakesList');
    const toggleEditBtn = document.getElementById('toggleEditBtn');
    const newScriptBtn = document.getElementById('newScriptBtn');
    const downloadGuideBtn = document.getElementById('downloadGuideBtn');
    const editorPanel = document.getElementById('editorPanel');
    const editRelPathInput = document.getElementById('editRelPathInput');
    const editTitleInput = document.getElementById('editTitleInput');
    const editLangInput = document.getElementById('editLangInput');
    const editScriptArea = document.getElementById('editScriptArea');
    const saveSynthBtn = document.getElementById('saveSynthBtn');
    const cancelEditBtn = document.getElementById('cancelEditBtn');
    const synthStatusMsg = document.getElementById('synthStatusMsg');
    const stickyStatusCard = document.getElementById('stickyStatusCard');
    const statusBadge = document.getElementById('statusBadge');
    const phraseCounter = document.getElementById('phraseCounter');
    const sweepBar = document.getElementById('sweepBar');
    const trackTitleLine = document.getElementById('trackTitleLine');
    const teleprompterList = document.getElementById('teleprompterList');

    function fmtTime(sec) {
      const s = Math.max(0, Math.floor(sec || 0));
      return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
    }

    function applyPlaybackSettings() {
      const rate = parseFloat(speedSlider.value);
      audio.playbackRate = rate;
      audio.defaultPlaybackRate = rate;
      if ('preservesPitch' in audio) audio.preservesPitch = true;
      if ('webkitPreservesPitch' in audio) audio.webkitPreservesPitch = true;
      audio.volume = parseFloat(volSlider.value);
      speedLabel.textContent = rate.toFixed(2) + '×';
    }

    function renderAudioSnapshot(snap, msg) {
      outSelect.innerHTML = '';
      (snap.outputs || []).forEach(o => {
        const opt = document.createElement('option');
        opt.value = String(o.id);
        opt.dataset.rawName = o.name;
        opt.textContent = o.display_label;
        if (o.is_default) opt.selected = true;
        outSelect.appendChild(opt);
      });
      micSelect.innerHTML = '';
      let activeInObj = null;
      (snap.inputs || []).forEach(i => {
        const opt = document.createElement('option');
        opt.value = String(i.id);
        opt.dataset.rawName = i.name;
        opt.dataset.gain = i.gain != null ? String(i.gain) : '';
        opt.dataset.gainSettable = i.gain_settable ? '1' : '0';
        opt.textContent = i.display_label;
        if (i.is_default) {
          opt.selected = true;
          activeInObj = i;
        }
        micSelect.appendChild(opt);
      });
      if (activeInObj && activeInObj.gain != null) {
        hwMicGainSlider.disabled = !activeInObj.gain_settable;
        hwMicGainSlider.value = String(activeInObj.gain);
        hwMicGainLabel.textContent = Math.round(activeInObj.gain * 100) + '%';
      } else {
        hwMicGainSlider.disabled = true;
        hwMicGainLabel.textContent = 'Fixed';
      }
      if (msg) {
        audioRouteStatus.textContent = msg;
        audioRouteStatus.classList.remove('hidden');
      }
    }

    function selectedInputRawName() {
      return micSelect.options[micSelect.selectedIndex]?.dataset?.rawName || 'Wireless Mic Rx';
    }

    function renderSavedTakes(takes) {
      if (!takes || !takes.length) {
        savedTakesDrawer.classList.add('hidden');
        return;
      }
      savedTakesDrawer.classList.remove('hidden');
      const cueCnt = takes.filter(t => t.kind === 'cue').length;
      const fullCnt = takes.length - cueCnt;
      savedTakesSummary.textContent = '🎙️ Saved Takes in This Folder (' + fullCnt + ' full take(s), ' + cueCnt + ' individual cue WAV(s) in ' + (folderCtx?.recordings_dir || 'folder') + ')';
      savedTakesList.innerHTML = '';
      takes.forEach(t => {
        const row = document.createElement('div');
        row.className = 'flex flex-wrap items-center justify-between gap-2 rounded-lg px-3 py-2 border ' +
          (t.kind === 'full' ? 'bg-emerald-950/50 border-emerald-500/40' : 'bg-slate-950/80 border-slate-800');
        const wavLink = t.wav_url ? (' · <a href="' + t.wav_url + '" download class="text-sky-300 underline">48kHz .wav</a>') : '';
        const durBadge = t.duration_s != null ? ('<span class="px-1.5 py-0.5 rounded bg-slate-800 text-emerald-300 font-mono text-[11px] mr-1.5">' + fmtTime(Math.round(t.duration_s)) + ' (' + t.duration_s + 's)</span>') : '';
        row.innerHTML =
          '<div class="min-w-0 truncate">' + durBadge + '<span class="font-mono text-slate-200">' + t.rel_path + '</span>' +
          ' <span class="text-slate-500">(' + t.size_mb + ' MB · ' + t.mtime + ')</span></div>' +
          '<div class="flex items-center gap-2">' +
            '<audio controls preload="metadata" src="' + t.url + '" class="h-7"></audio>' +
            '<a href="' + t.url + '" download class="text-emerald-300 underline font-semibold">Download</a>' + wavLink +
          '</div>';
        savedTakesList.appendChild(row);
      });
    }

    function populateFolderDropdown(ctx) {
      folderSelect.innerHTML = '';
      const seen = new Set();

      const addOpt = (parent, pathStr, labelStr) => {
        if (!pathStr || seen.has(pathStr)) return;
        seen.add(pathStr);
        const opt = document.createElement('option');
        opt.value = pathStr;
        opt.textContent = labelStr || pathStr;
        if (pathStr === ctx.folder) opt.selected = true;
        parent.appendChild(opt);
      };

      const grpRecent = document.createElement('optgroup');
      grpRecent.label = 'Active & Recent Folders';
      addOpt(grpRecent, ctx.folder, ctx.folder);
      (ctx.recent_folders || []).forEach(p => addOpt(grpRecent, p, p));
      folderSelect.appendChild(grpRecent);

      if (ctx.catalog_folders && ctx.catalog_folders.length) {
        const grpCat = document.createElement('optgroup');
        grpCat.label = 'Catalog Projects (narration_scripts.json)';
        ctx.catalog_folders.forEach(c => addOpt(grpCat, c.path, '🎬 ' + c.label + ' — ' + c.path));
        folderSelect.appendChild(grpCat);
      }
    }

    function renderScriptPills() {
      const scripts = folderCtx?.scripts || [];
      if (scripts.length <= 1) {
        scriptPillsRow.classList.add('hidden');
        scriptPillsRow.classList.remove('flex');
        scriptPillsRow.innerHTML = '';
        return;
      }
      scriptPillsRow.classList.remove('hidden');
      scriptPillsRow.classList.add('flex');
      scriptPillsRow.innerHTML = '';
      scripts.forEach(s => {
        const active = scriptSelect.value === s.rel_path;
        const btn = document.createElement('button');
        btn.className = 'px-3 py-1.5 rounded-lg text-xs font-semibold whitespace-nowrap transition ' +
          (active ? 'bg-sky-500 text-slate-950 font-bold shadow' : 'bg-slate-800 text-slate-300 hover:bg-slate-700');
        btn.textContent = s.label.replace(/\s*\[.*\]$/, '');
        btn.onclick = () => {
          scriptSelect.value = s.rel_path;
          onScriptChoiceChanged(true);
        };
        scriptPillsRow.appendChild(btn);
      });
    }

    async function openWorkspaceFolder(folderPath, preferredLang = '') {
      audio.pause();
      const qs = folderPath ? ('?folder=' + encodeURIComponent(folderPath)) : '';
      const r = await fetch('/api/open_folder' + qs);
      const ctx = await r.json();
      if (ctx.error) {
        alert('Folder error: ' + ctx.error);
        return;
      }
      mountFolderContext(ctx, preferredLang);
    }

    async function mountFolderContext(ctx, preferredLang = '') {
      folderCtx = ctx;
      headerFolderTitle.textContent = ctx.folder_name;
      if (ctx.is_agvs_project) {
        projectTypeBadge.textContent = '🎬 AGVS Movie Project';
        projectTypeBadge.className = 'px-2 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider bg-indigo-500/20 text-indigo-300 border border-indigo-500/40';
        agvsSyncWrap.classList.remove('hidden');
        agvsSyncWrap.classList.add('flex');
      } else {
        projectTypeBadge.textContent = '📁 Script Folder';
        projectTypeBadge.className = 'px-2 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider bg-amber-500/15 text-amber-300 border border-amber-500/30';
        agvsSyncWrap.classList.add('hidden');
        agvsSyncWrap.classList.remove('flex');
      }
      saveDestLine.textContent = '💾 Recorded takes save directly into: ' + ctx.recordings_dir + '/';
      populateFolderDropdown(ctx);
      renderSavedTakes(ctx.takes || []);

      scriptSelect.innerHTML = '';
      if (!ctx.scripts || ctx.scripts.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = '(No scripts in folder yet — click "+ New Script")';
        scriptSelect.appendChild(opt);
        renderScriptPills();
        teleprompterList.innerHTML = '<div class="card-surface border rounded-2xl p-6 text-sm text-slate-300">No script files found in <code>' + ctx.folder + '</code>. Click <strong>+ New Script</strong> above to create <code>narration_scripts.json</code> or a Markdown script right in this folder!</div>';
        return;
      }
      ctx.scripts.forEach(s => {
        const opt = document.createElement('option');
        opt.value = s.rel_path;
        opt.textContent = s.label;
        scriptSelect.appendChild(opt);
      });
      await onScriptChoiceChanged(true, preferredLang);
    }

    async function onScriptChoiceChanged(resetCue = true, preferredLang = '') {
      const sMeta = (folderCtx?.scripts || []).find(s => s.rel_path === scriptSelect.value);
      renderScriptPills();
      if (!sMeta) return;
      const langs = sMeta.langs && sMeta.langs.length ? sMeta.langs : ['en'];
      const prevLang = preferredLang || langSelect.value;
      langSelect.innerHTML = '';
      langs.forEach(l => {
        const opt = document.createElement('option');
        opt.value = l;
        opt.textContent = 'Lang: ' + l.toUpperCase();
        if (l === prevLang) opt.selected = true;
        langSelect.appendChild(opt);
      });
      if (resetCue) cueSelect.value = '';
      await loadActiveScript(resetCue);
    }

    function renderInstantDeckPreview(deck) {
      currentDeck = deck;
      currentManifest = null;
      playPauseBtn.disabled = true;
      recordBtn.disabled = true;
      trackTitleLine.textContent = deck.title + ' — Preparing California Diction guide...';
      phraseCounter.textContent = 'Preparing ' + deck.phrases.length + ' lines...';
      statusBadge.textContent = '⏳ SYNTHESIZING GUIDE AUDIO (SCRIPT TEXT LOADED BELOW)...';
      sweepBar.style.width = '18%';
      populateEditorFromDeck(deck);

      const allCues = deck.all_cues || [];
      if (allCues.length > 0) {
        cueSelect.disabled = false;
        const curF = deck.cue_filter || '';
        cueSelect.innerHTML = '<option value="">All Cues (' + allCues.length + ' cues — auto-slices WAVs!)</option>';
        const grpFrom = document.createElement('optgroup');
        grpFrom.label = '▶ Resume Walkthrough From Cue → End';
        allCues.forEach((ck, i) => {
          if (i === 0) return;
          const opt = document.createElement('option');
          opt.value = 'from:' + ck;
          opt.textContent = '▶ From Cue ' + String(i + 1).padStart(2, '0') + ' · ' + ck + ' → End (' + (allCues.length - i) + ' cues)';
          if ('from:' + ck === curF) opt.selected = true;
          grpFrom.appendChild(opt);
        });
        cueSelect.appendChild(grpFrom);

        const grpSingle = document.createElement('optgroup');
        grpSingle.label = '🎯 Single Cue Only';
        allCues.forEach((ck, i) => {
          const opt = document.createElement('option');
          opt.value = ck;
          opt.textContent = 'Cue ' + String(i + 1).padStart(2, '0') + ' · ' + ck;
          if (ck === curF) opt.selected = true;
          grpSingle.appendChild(opt);
        });
        cueSelect.appendChild(grpSingle);
      } else {
        cueSelect.disabled = true;
        cueSelect.innerHTML = '<option value="">Full Script</option>';
      }

      teleprompterList.innerHTML = '';
      deck.phrases.forEach((ph, pIdx) => {
        if (ph.section) {
          const secEl = document.createElement('div');
          secEl.className = 'text-xs font-bold uppercase tracking-wider text-indigo-400 pt-3 pb-0.5 px-1';
          secEl.textContent = ph.section;
          teleprompterList.appendChild(secEl);
        }
        const card = document.createElement('div');
        card.className = 'phrase-card card-surface rounded-2xl border border-slate-700 p-4 sm:p-5';
        const cueTag = ph.cue_key ? (' · <span class="text-indigo-300">' + ph.cue_key + '</span>') : '';
        card.innerHTML =
          '<div class="flex items-center justify-between text-xs text-slate-400 mb-2">' +
            '<span class="font-mono font-semibold">#' + (pIdx + 1) + cueTag + '</span>' +
            '<span class="font-mono text-amber-300">⏳ Generating California guide voice...</span>' +
          '</div>' +
          '<div class="text-xl sm:text-2xl md:text-3xl leading-snug font-medium tracking-tight text-slate-200">' +
            ph.text +
          '</div>';
        teleprompterList.appendChild(card);
      });
    }

    async function loadActiveScript(resetCue = false) {
      if (!folderCtx || !scriptSelect.value) return;
      const myToken = ++activeLoadToken;
      audio.pause();
      const chosenCue = resetCue ? '' : (cueSelect.value || '');

      try {
        // Step 1 (<10ms): Immediate text swap on screen!
        const qs = new URLSearchParams({
          folder: folderCtx.folder,
          rel_path: scriptSelect.value,
          lang: langSelect.value || 'en',
          voice: voiceSelect.value || 'Charon',
          cue_filter: chosenCue
        });
        const prevR = await fetch('/api/script_preview?' + qs.toString());
        const prevD = await prevR.json();
        if (myToken !== activeLoadToken) return;
        if (prevD.error) throw new Error(prevD.error);
        renderInstantDeckPreview(prevD.deck);

        // Step 2: Load / synthesize timed Karaoke audio guide
        const r = await fetch('/api/load_script', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            folder: folderCtx.folder,
            rel_path: scriptSelect.value,
            lang: langSelect.value || 'en',
            voice: voiceSelect.value || 'Charon',
            cue_filter: chosenCue
          })
        });
        const data = await r.json();
        if (myToken !== activeLoadToken) return;
        if (data.error) throw new Error(data.error);
        currentDeck = data.deck;
        mountManifest(data.manifest);
      } catch (e) {
        playPauseBtn.disabled = false;
        recordBtn.disabled = false;
        statusBadge.textContent = 'SCRIPT LOAD ERROR: ' + e.message;
      }
    }

    function mountManifest(manifest) {
      audio.pause();
      playPauseBtn.disabled = false;
      recordBtn.disabled = false;
      currentManifest = manifest;
      loopPhraseIdx = null;
      lastScrolledIdx = -1;
      voiceSelect.value = manifest.voice || 'Charon';
      audio.src = manifest.audio_url;
      audio.currentTime = 0;
      applyPlaybackSettings();
      downloadGuideBtn.href = manifest.audio_url;
      downloadGuideBtn.download = manifest.filename;
      saveDestLine.textContent = '💾 Recorded takes save directly into: ' + manifest.recordings_dir + '/';
      trackTitleLine.textContent = manifest.title + ' — ' + manifest.subtitle;
      phraseCounter.textContent = 'Phrase 0 / ' + manifest.phrases.length;
      statusBadge.textContent = 'READY — CLICK RED "RECORD UNISON TAKE" TO SAVE MIC VO, OR "PRACTICE ONLY" FOR DRY RUN';
      sweepBar.style.width = '0%';
      playPauseBtn.textContent = '🎧 Practice Only (No Mic)';
      renderScriptPills();
      renderPhrases(manifest);
      populateEditorFromDeck(currentDeck);
      clockReadout.textContent = '00:00 / ' + fmtTime(manifest.duration_s);
    }

    function populateEditorFromDeck(deck) {
      if (!deck) return;
      editRelPathInput.value = deck.rel_path || 'narration_scripts.json';
      editTitleInput.value = deck.title || '';
      editLangInput.value = deck.lang || 'en';
      const lines = [];
      (deck.phrases || []).forEach(p => {
        if (p.section && !String(p.section).startsWith('Cue · ')) {
          lines.push('## ' + p.section);
        }
        const prefix = p.cue_key ? ('[' + p.cue_key + '] ') : '';
        lines.push(prefix + (p.display || p.text || ''));
      });
      editScriptArea.value = lines.join('\n');
    }

    function renderPhrases(tr) {
      teleprompterList.innerHTML = '';
      tr.phrases.forEach((ph, pIdx) => {
        if (ph.section) {
          const secEl = document.createElement('div');
          secEl.className = 'text-xs font-bold uppercase tracking-wider text-sky-400 pt-3 pb-0.5 px-1';
          secEl.textContent = ph.section;
          teleprompterList.appendChild(secEl);
        }
        const card = document.createElement('div');
        card.id = 'phrase-card-' + pIdx;
        card.className = 'phrase-card card-surface rounded-2xl border p-4 sm:p-5 cursor-pointer hover:border-sky-400';
        card.onclick = () => jumpToPhrase(pIdx);

        const metaRow = document.createElement('div');
        metaRow.className = 'flex items-center justify-between text-xs text-slate-400 mb-2';
        const cueTag = ph.cue_key ? (' · <span class="text-indigo-300">' + ph.cue_key + '</span>') : '';
        metaRow.innerHTML = '<span class="font-mono font-semibold">#' + ph.idx + ' · ' + fmtTime(ph.start_s) + cueTag + '</span>' +
          '<span id="phrase-hint-' + pIdx + '" class="font-mono">Click to rehearse from here</span>';
        card.appendChild(metaRow);

        const textDiv = document.createElement('div');
        textDiv.className = 'text-xl sm:text-2xl md:text-3xl leading-snug font-medium tracking-tight flex flex-wrap gap-x-1.5 gap-y-1';
        ph.words.forEach((wObj, wIdx) => {
          const sp = document.createElement('span');
          sp.id = 'w-' + pIdx + '-' + wIdx;
          sp.className = 'word-token word-upcoming';
          sp.textContent = wObj.w;
          textDiv.appendChild(sp);
        });
        card.appendChild(textDiv);
        teleprompterList.appendChild(card);
      });
    }

    function jumpToPhrase(pIdx) {
      if (!currentManifest) return;
      const ph = currentManifest.phrases[pIdx];
      if (!ph) return;
      loopPhraseIdx = loopLineChk.checked ? pIdx : null;
      audio.currentTime = Math.max(0, ph.start_s - 0.9);
      applyPlaybackSettings();
      audio.play();
    }

    function tick() {
      if (!currentManifest) return;
      const tr = currentManifest;
      const t = audio.currentTime || 0;
      clockReadout.textContent = fmtTime(t) + ' / ' + fmtTime(tr.duration_s);

      if (loopLineChk.checked && loopPhraseIdx !== null) {
        const lph = tr.phrases[loopPhraseIdx];
        if (lph && t >= lph.end_s + 0.45) {
          audio.currentTime = Math.max(0, lph.start_s - 0.85);
        }
      } else {
        loopPhraseIdx = null;
      }

      const recPrefix = isRecordingMic ? '🔴 REC LIVE TO FOLDER · ' : '🎧 PRACTICE ONLY · ';

      if (t < tr.lead_in_s) {
        const rem = Math.max(0, tr.lead_in_s - t);
        statusBadge.textContent = rem > 0.85
          ? (recPrefix + 'COUNTDOWN: ' + Math.ceil(rem) + ' ...')
          : (recPrefix + 'INHALE NOW — SPEAK ON BEAT!');
        sweepBar.style.width = ((t / tr.lead_in_s) * 100).toFixed(1) + '%';
        phraseCounter.textContent = 'Lead-In → Phrase 1 / ' + tr.phrases.length;
      }

      let activeIdx = -1;
      let breathTargetIdx = -1;

      for (let i = 0; i < tr.phrases.length; i++) {
        const ph = tr.phrases[i];
        if (t >= ph.start_s && t <= ph.end_s) {
          activeIdx = i;
          break;
        }
        if (t > ph.end_s && ph.next_start_s !== null && t < ph.next_start_s) {
          breathTargetIdx = i + 1;
          const gapTotal = Math.max(0.1, ph.next_start_s - ph.end_s);
          const rem = Math.max(0, ph.next_start_s - t);
          statusBadge.textContent = recPrefix + 'BREATHE IN · NEXT LINE IN ' + rem.toFixed(1) + 's';
          sweepBar.style.width = (((t - ph.end_s) / gapTotal) * 100).toFixed(1) + '%';
          phraseCounter.textContent = 'Up Next: Phrase ' + (i + 2) + ' / ' + tr.phrases.length;
          break;
        }
      }

      if (activeIdx !== -1) {
        const ph = tr.phrases[activeIdx];
        const prog = Math.min(1, Math.max(0, (t - ph.start_s) / Math.max(0.1, ph.end_s - ph.start_s)));
        statusBadge.textContent = recPrefix + 'SPEAK IN UNISON · PHRASE ' + ph.idx;
        sweepBar.style.width = (prog * 100).toFixed(1) + '%';
        phraseCounter.textContent = 'Phrase ' + ph.idx + ' / ' + tr.phrases.length;
      } else if (tr.phrases.length && t >= tr.phrases[tr.phrases.length - 1].end_s) {
        statusBadge.textContent = 'TAKE COMPLETE — GREAT DICTION!';
        sweepBar.style.width = '100%';
      }

      const focusIdx = activeIdx !== -1 ? activeIdx : (breathTargetIdx !== -1 ? breathTargetIdx : (t < tr.lead_in_s ? 0 : -1));
      if (focusIdx !== -1 && focusIdx !== lastScrolledIdx && !audio.paused) {
        lastScrolledIdx = focusIdx;
        document.getElementById('phrase-card-' + focusIdx)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }

      tr.phrases.forEach((ph, pIdx) => {
        const card = document.getElementById('phrase-card-' + pIdx);
        const hint = document.getElementById('phrase-hint-' + pIdx);
        if (!card) return;
        const isCurrent = pIdx === activeIdx;
        const isUpNext = pIdx === breathTargetIdx || (t < tr.lead_in_s && pIdx === 0 && !audio.paused);
        const isPast = t > ph.end_s;

        if (isCurrent) {
          card.className = 'phrase-card card-surface rounded-2xl border-2 border-sky-400 p-4 sm:p-5 shadow-lg';
          if (hint) hint.textContent = isRecordingMic ? '🔴 RECORDING IN UNISON' : '● SPEAK IN UNISON';
        } else if (isUpNext) {
          card.className = 'phrase-card card-surface rounded-2xl border-2 border-amber-400 p-4 sm:p-5';
          if (hint) hint.textContent = '◐ INHALE — UP NEXT';
        } else if (isPast) {
          card.className = 'phrase-card card-surface rounded-2xl border p-4 sm:p-5 opacity-40 cursor-pointer';
          if (hint) hint.textContent = '✓ Done';
        } else {
          card.className = 'phrase-card card-surface rounded-2xl border p-4 sm:p-5 opacity-85 cursor-pointer';
          if (hint) hint.textContent = 'Click to rehearse';
        }

        ph.words.forEach((wObj, wIdx) => {
          const wEl = document.getElementById('w-' + pIdx + '-' + wIdx);
          if (!wEl) return;
          if (t >= wObj.s && t <= wObj.e + 0.04) {
            wEl.className = 'word-token word-active';
          } else if (t > wObj.e + 0.04) {
            wEl.className = 'word-token word-spoken';
          } else {
            wEl.className = 'word-token word-upcoming';
          }
        });
      });

      if (!audio.paused) rafId = requestAnimationFrame(tick);
    }

    function buildCueWindows(tr) {
      if (!tr || !tr.phrases) return [];
      const map = new Map();
      tr.phrases.forEach(p => {
        if (!p.cue_key) return;
        if (!map.has(p.cue_key)) {
          map.set(p.cue_key, { cue_key: p.cue_key, start_s: p.start_s, end_s: p.end_s });
        } else {
          const c = map.get(p.cue_key);
          c.start_s = Math.min(c.start_s, p.start_s);
          c.end_s = Math.max(c.end_s, p.end_s);
        }
      });
      return Array.from(map.values());
    }

    function setRecordingVisualState(active) {
      if (active) {
        stickyStatusCard.className = 'bg-rose-950/95 border-2 border-rose-500 rounded-2xl p-3.5 space-y-2 sticky top-2 z-30 shadow-xl shadow-rose-950/60 backdrop-blur';
        statusBadge.className = 'font-bold uppercase tracking-wider text-rose-200 min-w-0 truncate';
        stickyRecordBtn.textContent = '■ Stop & Save';
        stickyRecordBtn.className = 'px-3 py-1 rounded-lg text-[11px] font-bold bg-amber-400 text-slate-950 hover:bg-amber-300 whitespace-nowrap';
      } else {
        stickyStatusCard.className = 'card-surface border rounded-2xl p-3.5 space-y-2 sticky top-2 z-30 shadow-xl backdrop-blur';
        statusBadge.className = 'font-bold uppercase tracking-wider text-sky-400 min-w-0 truncate';
        stickyRecordBtn.textContent = '● Record';
        stickyRecordBtn.className = 'px-3 py-1 rounded-lg text-[11px] font-bold bg-rose-500 text-white hover:bg-rose-400 whitespace-nowrap';
      }
    }

    async function finishDirectRecording() {
      if (!isRecordingMic) return;
      isRecordingMic = false;
      setRecordingVisualState(false);
      recordBtn.textContent = '● Record Unison Take (Mic + Guide)';
      recordBtn.className = 'px-4 py-2.5 rounded-xl font-bold text-sm bg-rose-500 text-white shadow-lg shadow-rose-950/50 hover:bg-rose-400 disabled:opacity-40';
      recordingBanner.classList.remove('hidden');
      recordingBanner.textContent = '⏳ Mastering lossless 48 kHz CoreAudio PCM take (-16.0 LUFS 2-pass linear R128) & saving into folder...';
      try {
        if (pcmCaptureNode?.port) {
          await new Promise((resolve) => {
            pcmFlushResolver = resolve;
            pcmCaptureNode.port.postMessage('stop');
            setTimeout(resolve, 250);
          });
        }
        const wavBlob = encodeFloat32ChunksToWavBlob(pcmChunks, pcmSampleRate);
        pcmChunks = [];
        const metaParams = new URLSearchParams({
          folder: activeRecMeta?.folder || folderCtx.folder,
          script_kind: activeRecMeta?.script_kind || currentManifest.script_kind || 'narration_json',
          target_stem: activeRecMeta?.target_stem || (currentManifest.id + '_human_take'),
          lang: activeRecMeta?.lang || currentManifest.lang || 'en',
          cue_key: activeRecMeta?.cue_key || currentManifest.cue_filter || '',
          playback_rate: String(parseFloat(speedSlider.value) || 0.96),
          sync_agvs_build: (agvsSyncChk && agvsSyncChk.checked) ? '1' : '0',
          cue_windows: JSON.stringify(buildCueWindows(currentManifest))
        });
        const resp = await fetch('/api/upload_pcm_wav?' + metaParams.toString(), {
          method: 'POST',
          headers: {'Content-Type': 'audio/wav'},
          body: wavBlob
        });
        const res = await resp.json();
        if (res.error) throw new Error(res.error);
        if (res.takes) renderSavedTakes(res.takes);
        let extra = '';
        if (res.raw_peak_db !== undefined) {
          const clipWarn = (res.raw_clipped_samples || 0) > 5
            ? ('⚠️ Raw mic hit ' + res.raw_peak_db + ' dBFS (' + res.raw_clipped_samples + ' clipped samples — lower Mic Gain slider ~10%!)')
            : ('🎙️ Clean Lossless CoreAudio PCM: Raw Mic Peak ' + res.raw_peak_db + ' dBFS (0 clips ✓) → 2-Pass Linear R128 (-16.0 LUFS)');
          extra += '<div class="text-[11px] text-emerald-200 mt-0.5">' + clipWarn + '</div>';
        }
        if (res.sliced_cue_count > 0) {
          extra += '<div class="text-[11px] text-indigo-200 mt-1">✂️ Auto-sliced ' + res.sliced_cue_count + ' per-cue WAV(s) into <code>' + res.output_dir + '/</code></div>';
        }
        if (res.agvs_synced_count > 0) {
          extra += '<div class="text-[11px] text-sky-300 mt-0.5">⚡ Synced ' + res.agvs_synced_count + ' cue WAV(s) into AGVS Build Cache (ready for timeline render!)</div>';
        }
        recordingBanner.innerHTML =
          '<div class="space-y-0.5"><div>✓ Saved &amp; Mastered (-16.0 LUFS): <code>' + res.m4a_path + '</code></div>' + extra + '</div>' +
          '<div class="flex flex-wrap items-center gap-2">' +
            '<audio id="lastTakeAudio" controls src="' + res.download_url + '" class="h-8"></audio>' +
            '<button id="compareUnisonBtn" class="px-2.5 py-1.5 rounded-lg text-[11px] font-bold bg-sky-500/20 text-sky-200 border border-sky-400/40 hover:bg-sky-500/30" title="Play your recorded voice together with the Studio Coach in AirPods to compare diction & timing!">🔀 Hear Both (Me + Studio)</button>' +
            '<a href="' + res.download_url + '" download class="underline font-bold">.m4a</a>' +
          '</div>';
        const cmpBtn = document.getElementById('compareUnisonBtn');
        const takeAud = document.getElementById('lastTakeAudio');
        if (cmpBtn && takeAud) {
          cmpBtn.onclick = () => {
            if (!takeAud.paused && !audio.paused) {
              takeAud.pause();
              audio.pause();
              cmpBtn.textContent = '🔀 Hear Both (Me + Studio)';
              return;
            }
            const firstStart = currentManifest?.phrases?.[0]?.start_s ?? 3.0;
            applyPlaybackSettings();
            audio.currentTime = firstStart;
            takeAud.currentTime = 0;
            audio.play();
            takeAud.play();
            cmpBtn.textContent = '⏸ Stop Dual Playback';
            takeAud.onended = () => { cmpBtn.textContent = '🔀 Hear Both (Me + Studio)'; };
          };
        }
      } catch (e) {
        recordingBanner.textContent = 'Error mastering take: ' + e.message;
      }
    }

    recordBtn.onclick = async () => {
      if (!currentManifest || !folderCtx) return;
      if (isRecordingMic) {
        audio.pause();
        await finishDirectRecording();
        return;
      }
      try {
        // Ensure macOS CoreAudio is locked to DJI/USB mic (not AirPods headset mic!) before opening stream
        await fetch('/api/system_audio', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ auto_lock: true })
        });
        if (!monStream || !monCtx || monCtx.state === 'closed') {
          await startOrRefreshLiveMicMonitor();
        }
        if (monCtx && monCtx.state === 'suspended') {
          await monCtx.resume();
        }
        if (!monStream) {
          throw new Error('Microphone permission not granted in Chrome for 127.0.0.1:8765.');
        }
        audio.pause();
        pcmChunks = [];
        if (pcmCaptureNode?.port) pcmCaptureNode.port.postMessage('start');
        activeRecMeta = {
          folder: folderCtx.folder,
          script_kind: currentManifest.script_kind || 'narration_json',
          target_stem: currentManifest.id + '_human_take',
          lang: currentManifest.lang || 'en',
          cue_key: currentManifest.cue_filter || ''
        };
        const trackLbl = monStream.getAudioTracks()[0]?.label || selectedInputRawName();
        isRecordingMic = true;
        setRecordingVisualState(true);
        recordBtn.textContent = '■ Stop & Save Recording';
        recordBtn.className = 'px-4 py-2.5 rounded-xl font-bold text-sm bg-amber-400 text-slate-950 shadow-lg hover:bg-amber-300';
        recordingBanner.classList.remove('hidden');
        recordingBanner.textContent = '🔴 LIVE RECORDING 48 kHz CoreAudio PCM (' + trackLbl + ') → ' + currentManifest.recordings_dir + '/';
        audio.currentTime = 0;
        lastScrolledIdx = -1;
        applyPlaybackSettings();
        audio.play();
      } catch (e) {
        alert('Microphone capture error: ' + e.message);
      }
    };

    // Event bindings
    folderSelect.onchange = () => {
      if (folderSelect.value) openWorkspaceFolder(folderSelect.value);
    };
    browseFolderBtn.onclick = async () => {
      browseFolderBtn.disabled = true;
      browseFolderBtn.textContent = '📂 Choosing in Finder...';
      try {
        const r = await fetch('/api/browse_folder', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ current_folder: folderCtx?.folder || '' })
        });
        const data = await r.json();
        if (data.ctx) mountFolderContext(data.ctx);
      } finally {
        browseFolderBtn.disabled = false;
        browseFolderBtn.textContent = '📂 Browse Folder...';
      }
    };
    openFinderBtn.onclick = async () => {
      if (!folderCtx) return;
      await fetch('/api/reveal_output', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ folder: folderCtx.folder, recordings_dir: currentManifest?.recordings_dir || folderCtx.recordings_dir })
      });
    };

    scriptSelect.onchange = () => onScriptChoiceChanged(true);
    langSelect.onchange = () => loadActiveScript(false);
    cueSelect.onchange = () => loadActiveScript(false);
    voiceSelect.onchange = () => loadActiveScript(false);

    outSelect.onchange = async () => {
      const r = await fetch('/api/system_audio', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ output_id: parseInt(outSelect.value, 10) })
      });
      const snap = await r.json();
      renderAudioSnapshot(snap, '✓ macOS Output locked to: ' + (outSelect.options[outSelect.selectedIndex]?.textContent || ''));
      updateMonitorGain();
    };
    micSelect.onchange = async () => {
      const r = await fetch('/api/system_audio', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ input_id: parseInt(micSelect.value, 10) })
      });
      const snap = await r.json();
      renderAudioSnapshot(snap, '✓ macOS Input locked to: ' + (micSelect.options[micSelect.selectedIndex]?.textContent || ''));
      await startOrRefreshLiveMicMonitor();
    };
    let gainDebounce = null;
    hwMicGainSlider.oninput = () => {
      const g = parseFloat(hwMicGainSlider.value || '0.72');
      hwMicGainLabel.textContent = Math.round(g * 100) + '%';
      if (gainDebounce) clearTimeout(gainDebounce);
      gainDebounce = setTimeout(async () => {
        const devId = parseInt(micSelect.value || '0', 10);
        if (!devId) return;
        await fetch('/api/mic_gain', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ input_id: devId, gain: g })
        });
      }, 60);
    };

    // Auto-reclaim DJI USB Mic & AirPods Stereo whenever Bluetooth/USB hardware connects mid-session!
    if (navigator.mediaDevices) {
      navigator.mediaDevices.addEventListener('devicechange', async () => {
        if (isRecordingMic) return;
        try {
          const r = await fetch('/api/system_audio', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ auto_lock: true })
          });
          const snap = await r.json();
          const curOut = (snap.outputs || []).find(o => o.is_default)?.display_label || '';
          const curIn = (snap.inputs || []).find(i => i.is_default)?.display_label || '';
          renderAudioSnapshot(snap, '🔄 Auto-routed on device change: Output → ' + curOut + '  |  Input → ' + curIn);
          await startOrRefreshLiveMicMonitor();
        } catch (_) {}
      });
    }

    lockAudioBtn.onclick = async () => {
      const r = await fetch('/api/system_audio', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ auto_lock: true })
      });
      const snap = await r.json();
      const curOut = (snap.outputs || []).find(o => o.is_default)?.display_label || 'Default';
      const curIn = (snap.inputs || []).find(i => i.is_default)?.display_label || 'Default';
      renderAudioSnapshot(snap, '✓ Locked Output → ' + curOut + '  |  Input → ' + curIn);
    };
    testMicBtn.onclick = async () => {
      const devName = selectedInputRawName();
      testMicBtn.disabled = true;
      testMicBtn.textContent = 'Listening...';
      audioRouteStatus.classList.remove('hidden');
      audioRouteStatus.textContent = '🎙️ Sampling ' + devName + ' (speak or tap your mic now)...';
      try {
        const r = await fetch('/api/mic_test?device=' + encodeURIComponent(devName));
        const res = await r.json();
        if (res.voice_level_strong) {
          audioRouteStatus.textContent = '✓ ' + devName + ' STRONG SIGNAL — Peak ' + res.peak_db + ' dBFS (transmitter awake & ready!)';
        } else if (res.signal_detected) {
          audioRouteStatus.textContent = '⚠️ ' + devName + ' USB receiver live (quiet floor ' + res.peak_db + ' dBFS) — speak/tap your clip-on TX while clicking Check Mic to confirm TX power LED is ON!';
        } else {
          audioRouteStatus.textContent = '⚠️ ' + devName + ' silent (-inf dB) — turn ON your microphone transmitter!';
        }
      } catch (e) {
        audioRouteStatus.textContent = 'Mic check error: ' + e.message;
      } finally {
        testMicBtn.disabled = false;
        testMicBtn.textContent = 'Check Mic';
      }
    };

    toggleEditBtn.onclick = () => {
      editorPanel.classList.toggle('hidden');
      if (!editorPanel.classList.contains('hidden')) {
        populateEditorFromDeck(currentDeck);
        editScriptArea.focus();
      }
    };
    cancelEditBtn.onclick = () => editorPanel.classList.add('hidden');

    newScriptBtn.onclick = () => {
      if (!folderCtx) return;
      const fname = prompt('New script filename inside ' + folderCtx.folder_name + ' (e.g. narration_scripts.json or my_script.md):', 'narration_scripts.json');
      if (!fname) return;
      const isNarr = fname.endsWith('narration_scripts.json');
      currentDeck = {
        id: fname.replace(/\W+/g, '_'),
        script_kind: isNarr ? 'narration_json' : (fname.endsWith('.json') ? 'deck_json' : 'text_file'),
        rel_path: fname,
        folder: folderCtx.folder,
        title: fname,
        lang: 'en',
        voice: voiceSelect.value || 'Charon',
        phrases: [
          { cue_key: isNarr ? 'cue01_intro' : '', section: isNarr ? 'Cue · cue01_intro' : 'Opening', text: 'Write your spoken lines here, one breathable phrase per line.' }
        ]
      };
      populateEditorFromDeck(currentDeck);
      editorPanel.classList.remove('hidden');
      editScriptArea.select();
    };

    saveSynthBtn.onclick = async () => {
      if (!folderCtx) return;
      const rawLines = editScriptArea.value.split('\n');
      const phrases = [];
      let pendingSec = '';
      for (const raw of rawLines) {
        const ln = raw.trim();
        if (!ln) continue;
        if (ln.startsWith('##')) {
          pendingSec = ln.replace(/^#+\s*/, '').trim();
          continue;
        }
        let ck = '';
        let txt = ln;
        const m = ln.match(/^\[([a-zA-Z0-9_\-]+)\]\s*(.+)$/);
        if (m) { ck = m[1]; txt = m[2].trim(); }
        const entry = { text: txt };
        if (ck) {
          entry.cue_key = ck;
          if (!phrases.some(x => x.cue_key === ck)) entry.section = 'Cue · ' + ck;
        } else if (pendingSec) {
          entry.section = pendingSec;
          pendingSec = '';
        }
        phrases.push(entry);
      }
      if (!phrases.length) {
        alert('Enter at least one spoken phrase.');
        return;
      }
      saveSynthBtn.disabled = true;
      saveSynthBtn.textContent = '⏳ Saving & Synthesizing...';
      synthStatusMsg.textContent = 'Saving script into ' + folderCtx.folder + ' & synthesizing Karaoke...';
      try {
        const relPath = editRelPathInput.value.trim() || (currentDeck?.rel_path || 'narration_scripts.json');
        const kind = relPath.endsWith('narration_scripts.json')
          ? 'narration_json'
          : (relPath.endsWith('.json') ? 'deck_json' : 'text_file');
        const lang = (editLangInput.value.trim() || currentDeck?.lang || 'en').toLowerCase();
        const r = await fetch('/api/save_script', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            folder: folderCtx.folder,
            rel_path: relPath,
            script_kind: kind,
            lang,
            title: editTitleInput.value.trim() || relPath,
            voice: voiceSelect.value || 'Charon',
            cue_filter: currentDeck?.cue_filter || '',
            phrases
          })
        });
        const data = await r.json();
        if (data.error) throw new Error(data.error);
        folderCtx = data.ctx;
        populateFolderDropdown(folderCtx);
        scriptSelect.innerHTML = '';
        folderCtx.scripts.forEach(s => {
          const opt = document.createElement('option');
          opt.value = s.rel_path;
          opt.textContent = s.label;
          if (s.rel_path === data.saved_rel_path) opt.selected = true;
          scriptSelect.appendChild(opt);
        });
        currentDeck = data.deck;
        mountManifest(data.manifest);
        synthStatusMsg.textContent = '✓ Saved & Karaoke updated!';
        setTimeout(() => {
          editorPanel.classList.add('hidden');
          synthStatusMsg.textContent = '';
        }, 650);
      } catch (e) {
        synthStatusMsg.textContent = 'Error: ' + e.message;
      } finally {
        saveSynthBtn.disabled = false;
        saveSynthBtn.textContent = '✨ Save to Folder & Generate Karaoke';
      }
    };

    function togglePracticePlay() {
      if (!currentManifest) return;
      if (monCtx && monCtx.state === 'suspended') monCtx.resume().catch(() => {});
      if (!monStream && liveMonitorChk.checked) startOrRefreshLiveMicMonitor();
      if (audio.paused) {
        if (audio.ended || audio.currentTime >= currentManifest.duration_s - 0.2) {
          audio.currentTime = 0;
          lastScrolledIdx = -1;
        }
        applyPlaybackSettings();
        audio.play();
      } else {
        audio.pause();
      }
    }

    stickyRecordBtn.onclick = () => recordBtn.click();
    stickyPauseBtn.onclick = () => playPauseBtn.click();

    audio.addEventListener('play', () => {
      playPauseBtn.textContent = isRecordingMic ? '⏸ Pause Guide' : '⏸ Pause Practice';
      stickyPauseBtn.textContent = '⏸ Pause';
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(tick);
    });
    audio.addEventListener('pause', () => {
      playPauseBtn.textContent = audio.currentTime > 0.2 ? '🎧 Resume Practice' : '🎧 Practice Only (No Mic)';
      stickyPauseBtn.textContent = audio.currentTime > 0.2 ? '▶ Resume' : '🎧 Practice';
      if (rafId) cancelAnimationFrame(rafId);
      tick();
    });
    audio.addEventListener('ended', async () => {
      playPauseBtn.textContent = '🎧 Practice Only (No Mic)';
      stickyPauseBtn.textContent = '🎧 Practice';
      if (isRecordingMic) await finishDirectRecording();
      if (rafId) cancelAnimationFrame(rafId);
      tick();
    });

    playPauseBtn.onclick = togglePracticePlay;
    restartBtn.onclick = () => {
      audio.pause();
      audio.currentTime = 0;
      lastScrolledIdx = -1;
      applyPlaybackSettings();
      audio.play();
    };
    speedSlider.oninput = applyPlaybackSettings;
    volSlider.oninput = applyPlaybackSettings;

    window.addEventListener('keydown', (e) => {
      if (e.code === 'Space' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
        e.preventDefault();
        togglePracticePlay();
      }
    });

    async function initStudio() {
      const urlParams = new URLSearchParams(window.location.search);
      const qFolder = urlParams.get('folder') || '';
      const qLang = urlParams.get('lang') || '';
      const r = await fetch('/api/init?auto_lock=1' + (qFolder ? '&folder=' + encodeURIComponent(qFolder) : ''));
      const data = await r.json();
      if (data.audio) {
        const curOut = (data.audio.outputs || []).find(o => o.is_default)?.display_label || '';
        const curIn = (data.audio.inputs || []).find(i => i.is_default)?.display_label || '';
        renderAudioSnapshot(data.audio, '✓ Active Routing: Output → ' + curOut + '  |  Input → ' + curIn);
      }
      if (data.ctx) {
        await mountFolderContext(data.ctx, qLang);
      }
      startOrRefreshLiveMicMonitor();
    }

    initStudio();
  </script>
</body>
</html>
"""


class UnisonStudioHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except BrokenPipeError:
            pass

    def _serve_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(404)
            return
        ext = path.suffix.lower()
        mime = "audio/mp4" if ext == ".m4a" else ("audio/wav" if ext == ".wav" else "application/octet-stream")
        data = path.read_bytes()
        try:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(data)
        except BrokenPipeError:
            pass

    def _resolve_initial_folder(self, qs_folder: str = "") -> Path:
        if qs_folder and Path(qs_folder).expanduser().is_dir():
            return Path(qs_folder).expanduser().resolve()
        if INITIAL_FOLDER_OVERRIDE and INITIAL_FOLDER_OVERRIDE.exists():
            return INITIAL_FOLDER_OVERRIDE.resolve()
        st = load_studio_state()
        last = st.get("last_folder") or ""
        if last and Path(last).is_dir():
            return Path(last).resolve()
        return Path.cwd().resolve()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if p in ("/", "/index.html"):
            raw = STUDIO_UI_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return

        if p == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if p == "/api/init":
            auto_lock = (qs.get("auto_lock") or ["0"])[0] == "1"
            audio_snap = CORE_AUDIO.auto_prefer_headphones_and_usb_mic() if auto_lock else CORE_AUDIO.snapshot()
            folder = self._resolve_initial_folder((qs.get("folder") or [""])[0])
            self._send_json({"audio": audio_snap, "voices": COACH_VOICES, "ctx": build_folder_context(folder)})
            return

        if p == "/api/open_folder":
            folder = self._resolve_initial_folder((qs.get("folder") or [""])[0])
            self._send_json(build_folder_context(folder))
            return

        if p == "/api/mic_test":
            dev_name = (qs.get("device") or ["Wireless Mic Rx"])[0]
            try:
                self._send_json(probe_mic_level(dev_name, find_ffmpeg()))
            except Exception as exc:
                self._send_json({"error": str(exc), "signal_detected": False}, 500)
            return

        if p == "/api/script_preview":
            try:
                folder = Path((qs.get("folder") or [""])[0]).expanduser().resolve()
                rel_path = (qs.get("rel_path") or [""])[0]
                lang = (qs.get("lang") or ["en"])[0]
                voice = (qs.get("voice") or ["Charon"])[0]
                cue_filter = (qs.get("cue_filter") or [""])[0]
                deck, _ = load_script_as_deck(folder, rel_path, lang=lang, voice=voice, cue_filter=cue_filter)
                self._send_json({"deck": deck})
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)
            return

        if p == "/api/file":
            folder_s = (qs.get("folder") or [""])[0]
            sub_s = (qs.get("sub") or [""])[0]
            if not folder_s or not sub_s:
                self.send_error(400)
                return
            sub_rel = Path(sub_s)
            if sub_rel.is_absolute() or ".." in sub_rel.parts:
                self.send_error(403)
                return
            folder = Path(folder_s).expanduser().resolve()
            target = (folder / sub_rel).resolve()
            allowed_roots = [
                folder,
                get_folder_recordings_dir(folder).resolve(),
                get_folder_guides_dir(folder).resolve(),
            ]
            if not any(target == root or str(target).startswith(str(root) + "/") for root in allowed_roots):
                self.send_error(403)
                return
            self._serve_file(target)
            return

        self.send_error(404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""

        if p == "/api/upload_pcm_wav":
            import tempfile
            try:
                folder = Path((qs.get("folder") or [""])[0]).expanduser().resolve()
                script_kind = (qs.get("script_kind") or ["narration_json"])[0]
                target_stem = (qs.get("target_stem") or ["unison_take"])[0]
                lang = (qs.get("lang") or ["en"])[0]
                cue_key = (qs.get("cue_key") or [""])[0]
                playback_rate = float((qs.get("playback_rate") or ["1.0"])[0])
                sync_agvs = (qs.get("sync_agvs_build") or ["1"])[0] == "1"
                cue_windows = json.loads((qs.get("cue_windows") or ["[]"])[0])
                with tempfile.NamedTemporaryFile(prefix="unison_pcm_", suffix=".wav", delete=False) as tf:
                    tf.write(body)
                    raw_wav = Path(tf.name)
                try:
                    # 0.00s HTTP spawn offset because PCM capture starts synchronously with audio.play()!
                    res = master_take_into_folder(
                        raw_wav,
                        folder,
                        script_kind=script_kind,
                        target_stem=target_stem,
                        lang=lang,
                        cue_key=cue_key,
                        cue_windows=cue_windows,
                        playback_rate=playback_rate,
                        sync_agvs_build=sync_agvs,
                        audio_play_offset_s=0.0,
                    )
                    res["takes"] = list_folder_saved_takes(folder)
                    self._send_json(res)
                finally:
                    raw_wav.unlink(missing_ok=True)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return

        req = json.loads(body.decode("utf-8")) if body else {}

        try:
            if p == "/api/system_audio":
                if req.get("auto_lock"):
                    self._send_json(CORE_AUDIO.auto_prefer_headphones_and_usb_mic())
                else:
                    self._send_json(
                        CORE_AUDIO.set_routing(
                            input_id=req.get("input_id"),
                            output_id=req.get("output_id"),
                        )
                    )
                return

            if p == "/api/browse_folder":
                cur = Path(req["current_folder"]).expanduser() if req.get("current_folder") else None
                picked = choose_macos_folder_dialog(cur)
                if not picked:
                    self._send_json({"cancelled": True})
                    return
                self._send_json({"ctx": build_folder_context(picked)})
                return

            if p == "/api/reveal_output":
                out_d = Path(req.get("recordings_dir") or req.get("folder") or ".").expanduser().resolve()
                out_d.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["/usr/bin/open", str(out_d)])
                self._send_json({"opened": str(out_d)})
                return

            if p == "/api/load_script":
                folder = Path(req["folder"]).expanduser().resolve()
                deck, phon = load_script_as_deck(
                    folder,
                    req["rel_path"],
                    lang=req.get("lang", "en"),
                    voice=req.get("voice", "Charon"),
                    cue_filter=req.get("cue_filter", ""),
                )
                manifest = synthesize_deck_guide(folder, deck, custom_phonetics=phon)
                self._send_json({"deck": deck, "manifest": manifest})
                return

            if p == "/api/save_script":
                folder = Path(req["folder"]).expanduser().resolve()
                saved_rel = save_edited_script(
                    folder=folder,
                    rel_path=req["rel_path"],
                    script_kind=req.get("script_kind", "narration_json"),
                    lang=req.get("lang", "en"),
                    title=req.get("title", ""),
                    phrases=req.get("phrases", []),
                    cue_filter=req.get("cue_filter", ""),
                )
                deck, phon = load_script_as_deck(
                    folder,
                    saved_rel,
                    lang=req.get("lang", "en"),
                    voice=req.get("voice", "Charon"),
                    cue_filter=req.get("cue_filter", ""),
                )
                manifest = synthesize_deck_guide(folder, deck, custom_phonetics=phon)
                self._send_json(
                    {
                        "saved_rel_path": saved_rel,
                        "deck": deck,
                        "manifest": manifest,
                        "ctx": build_folder_context(folder),
                    }
                )
                return

            if p == "/api/mic_gain":
                dev_id = int(req["input_id"])
                new_g = CORE_AUDIO.set_input_gain(dev_id, float(req["gain"]))
                self._send_json({"input_id": dev_id, "gain": new_g, "audio": CORE_AUDIO.snapshot()})
                return

            if p == "/api/record_start":
                # Guard against macOS Bluetooth hijacking input to AirPods 16kHz SCO headset mic when DJI/USB mic exists!
                snap = CORE_AUDIO.snapshot()
                req_dev = req.get("device_name") or ""
                dji_or_usb = next((i for i in snap["inputs"] if i["is_dji"] or i["is_usb_mic"]), None)
                if ("airpods" in req_dev.lower() or not any(i["name"] == req_dev for i in snap["inputs"])) and dji_or_usb:
                    CORE_AUDIO.set_routing(input_id=dji_or_usb["id"])
                    dev_name = dji_or_usb["name"]
                else:
                    dev_name = req_dev or (dji_or_usb["name"] if dji_or_usb else "MacBook Air Microphone")
                meta = {
                    "folder": req["folder"],
                    "script_kind": req.get("script_kind") or "narration_json",
                    "target_stem": req.get("target_stem") or "unison_take",
                    "lang": req.get("lang") or "en",
                    "cue_key": req.get("cue_key") or "",
                }
                self._send_json(RECORDER.start(dev_name, meta))
                return

            if p == "/api/record_stop":
                raw_wav, meta = RECORDER.stop()
                try:
                    folder = Path(meta["folder"]).expanduser().resolve()
                    res = master_take_into_folder(
                        raw_wav,
                        folder,
                        script_kind=str(meta.get("script_kind") or "narration_json"),
                        target_stem=str(meta.get("target_stem") or "unison_take"),
                        lang=str(meta.get("lang") or "en"),
                        cue_key=str(meta.get("cue_key") or ""),
                        cue_windows=req.get("cue_windows") or [],
                        playback_rate=float(req.get("playback_rate") or 1.0),
                        sync_agvs_build=bool(req.get("sync_agvs_build", True)),
                    )
                    res["takes"] = list_folder_saved_takes(folder)
                    self._send_json(res)
                finally:
                    raw_wav.unlink(missing_ok=True)
                return

            self.send_error(404)
        except Exception as exc:
            self._send_json({"error": str(exc)}, 500)


class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True


def serve_studio(port: int = 8765, initial_folder: Optional[Path] = None) -> None:
    global INITIAL_FOLDER_OVERRIDE
    INITIAL_FOLDER_OVERRIDE = initial_folder
    CORE_AUDIO.auto_prefer_headphones_and_usb_mic()
    with ThreadedTCPServer(("127.0.0.1", port), UnisonStudioHandler) as httpd:
        print(f"Unison VO Studio live at http://127.0.0.1:{port}", flush=True)
        httpd.serve_forever()
