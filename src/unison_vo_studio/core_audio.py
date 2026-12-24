"""
Native macOS CoreAudio device routing & direct 48 kHz AVFoundation uncompressed recorder.
"""

from __future__ import annotations

import ctypes
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


def _fourcc(code: str) -> int:
    return (ord(code[0]) << 24) | (ord(code[1]) << 16) | (ord(code[2]) << 8) | ord(code[3])


class MacCoreAudioBridge:
    """Zero-dependency macOS CoreAudio device enumerator and default Input/Output switcher."""

    def __init__(self) -> None:
        self._ca = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        self._cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self._cf.CFStringGetCString.restype = ctypes.c_bool
        self._cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]

    def _get_str(self, obj_id: int, sel: str, scope: str = "glob") -> str:
        addr = _AudioObjectPropertyAddress(_fourcc(sel), _fourcc(scope), 0)
        ref = ctypes.c_void_p()
        sz = ctypes.c_uint32(ctypes.sizeof(ref))
        st = self._ca.AudioObjectGetPropertyData(obj_id, ctypes.byref(addr), 0, None, ctypes.byref(sz), ctypes.byref(ref))
        if st == 0 and ref.value:
            buf = ctypes.create_string_buffer(512)
            ok = self._cf.CFStringGetCString(ref.value, buf, 512, 0x08000100)
            self._cf.CFRelease(ref.value)
            if ok:
                return buf.value.decode("utf-8", "replace")
        return ""

    def _get_default_id(self, sel: str) -> int:
        addr = _AudioObjectPropertyAddress(_fourcc(sel), _fourcc("glob"), 0)
        dev = ctypes.c_uint32(0)
        sz = ctypes.c_uint32(4)
        self._ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(sz), ctypes.byref(dev))
        return int(dev.value)

    def _set_default_id(self, sel: str, dev_id: int) -> bool:
        addr = _AudioObjectPropertyAddress(_fourcc(sel), _fourcc("glob"), 0)
        val = ctypes.c_uint32(int(dev_id))
        return self._ca.AudioObjectSetPropertyData(1, ctypes.byref(addr), 0, None, 4, ctypes.byref(val)) == 0

    def _stream_count(self, dev_id: int, scope: str) -> int:
        addr = _AudioObjectPropertyAddress(_fourcc("stm#"), _fourcc(scope), 0)
        sz = ctypes.c_uint32(0)
        if self._ca.AudioObjectGetPropertyDataSize(dev_id, ctypes.byref(addr), 0, None, ctypes.byref(sz)) == 0:
            return int(sz.value // 4)
        return 0

    def get_input_gain(self, dev_id: int) -> tuple[Optional[float], bool]:
        """Returns (gain_scalar_0_to_1, is_settable) for a CoreAudio input device."""
        for elem in (0, 1, 2):
            for sel in ("volm", "vmvc"):
                addr = _AudioObjectPropertyAddress(_fourcc(sel), _fourcc("inpt"), elem)
                if self._ca.AudioObjectHasProperty(int(dev_id), ctypes.byref(addr)):
                    val = ctypes.c_float(0.0)
                    sz = ctypes.c_uint32(4)
                    st = self._ca.AudioObjectGetPropertyData(
                        int(dev_id), ctypes.byref(addr), 0, None, ctypes.byref(sz), ctypes.byref(val)
                    )
                    writable = ctypes.c_uint8(0)
                    self._ca.AudioObjectIsPropertySettable(int(dev_id), ctypes.byref(addr), ctypes.byref(writable))
                    if st == 0:
                        return (round(float(val.value), 3), bool(writable.value))
        return (None, False)

    def set_input_gain(self, dev_id: int, gain_scalar: float) -> Optional[float]:
        """Sets hardware/CoreAudio input volume scalar (0.05..1.00) on the given input device."""
        clamped = max(0.05, min(1.0, float(gain_scalar)))
        applied = False
        for elem in (0, 1, 2):
            for sel in ("volm", "vmvc"):
                addr = _AudioObjectPropertyAddress(_fourcc(sel), _fourcc("inpt"), elem)
                if self._ca.AudioObjectHasProperty(int(dev_id), ctypes.byref(addr)):
                    writable = ctypes.c_uint8(0)
                    self._ca.AudioObjectIsPropertySettable(int(dev_id), ctypes.byref(addr), ctypes.byref(writable))
                    if writable.value:
                        val = ctypes.c_float(clamped)
                        if self._ca.AudioObjectSetPropertyData(int(dev_id), ctypes.byref(addr), 0, None, 4, ctypes.byref(val)) == 0:
                            applied = True
        new_val, _ = self.get_input_gain(int(dev_id))
        return new_val if applied else new_val

    def snapshot(self) -> dict[str, Any]:
        addr = _AudioObjectPropertyAddress(_fourcc("dev#"), _fourcc("glob"), 0)
        sz = ctypes.c_uint32(0)
        self._ca.AudioObjectGetPropertyDataSize(1, ctypes.byref(addr), 0, None, ctypes.byref(sz))
        count = max(0, sz.value // 4)
        arr = (ctypes.c_uint32 * count)()
        self._ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(sz), arr)

        def_in = self._get_default_id("dIn ")
        def_out = self._get_default_id("dOut")
        inputs: list[dict[str, Any]] = []
        outputs: list[dict[str, Any]] = []

        for raw_id in arr:
            d_id = int(raw_id)
            name = self._get_str(d_id, "lnam")
            mfg = self._get_str(d_id, "lmak")
            uid = self._get_str(d_id, "uid ")
            in_cnt = self._stream_count(d_id, "inpt")
            out_cnt = self._stream_count(d_id, "outp")
            low_all = f"{name} {mfg} {uid}".lower()
            is_dji = ("dji" in low_all) or ("wireless mic" in name.lower())
            is_usb_mic = is_dji or ("usb" in low_all)
            is_airpods = "airpods" in name.lower()

            if in_cnt > 0:
                gain_val, gain_settable = self.get_input_gain(d_id)
                if is_dji:
                    disp = f"DJI Mic — {name} (USB 48kHz)"
                elif is_airpods:
                    disp = f"{name} (⚠️ BT Headset Mic — Avoid, use USB/Built-in)"
                elif "built-in" in uid.lower() or "builtin" in uid.lower():
                    disp = f"{name} (Built-in)"
                else:
                    disp = f"{name} ({mfg})" if mfg and mfg not in name else name
                inputs.append(
                    {
                        "id": d_id,
                        "name": name,
                        "manufacturer": mfg,
                        "uid": uid,
                        "display_label": disp,
                        "is_dji": is_dji,
                        "is_usb_mic": is_usb_mic,
                        "is_airpods": is_airpods,
                        "is_default": d_id == def_in,
                        "gain": gain_val,
                        "gain_settable": gain_settable,
                    }
                )

            if out_cnt > 0:
                if is_airpods:
                    disp = f"{name} (Bluetooth Stereo)"
                elif "built-in" in uid.lower() or "builtin" in uid.lower():
                    disp = f"{name} (Built-in)"
                else:
                    disp = name
                outputs.append(
                    {
                        "id": d_id,
                        "name": name,
                        "manufacturer": mfg,
                        "uid": uid,
                        "display_label": disp,
                        "is_airpods": is_airpods,
                        "is_default": d_id == def_out,
                    }
                )

        inputs.sort(key=lambda x: (0 if x["is_dji"] else (1 if x["is_usb_mic"] else (3 if x["is_airpods"] else 2)), x["name"]))
        outputs.sort(key=lambda x: (0 if x["is_airpods"] else 1, x["name"]))
        return {
            "default_input_id": def_in,
            "default_output_id": def_out,
            "inputs": inputs,
            "outputs": outputs,
        }

    def set_routing(self, input_id: Optional[int] = None, output_id: Optional[int] = None) -> dict[str, Any]:
        if output_id:
            self._set_default_id("dOut", int(output_id))
            self._set_default_id("sOut", int(output_id))
        if input_id:
            self._set_default_id("dIn ", int(input_id))
        return self.snapshot()

    def auto_prefer_headphones_and_usb_mic(self) -> dict[str, Any]:
        snap = self.snapshot()
        airpods_out = next((o for o in snap["outputs"] if o["is_airpods"]), None)
        dji_in = next((i for i in snap["inputs"] if i["is_dji"]), None) or next(
            (i for i in snap["inputs"] if i["is_usb_mic"]), None
        )
        new_out = airpods_out["id"] if airpods_out else None
        new_in = dji_in["id"] if dji_in else None
        if not new_in:
            cur_in = next((i for i in snap["inputs"] if i["is_default"]), None)
            if cur_in and cur_in["is_airpods"]:
                non_bt = next((i for i in snap["inputs"] if not i["is_airpods"]), None)
                if non_bt:
                    new_in = non_bt["id"]
        if new_out or new_in:
            snap = self.set_routing(input_id=new_in, output_id=new_out)
        # Calibrated MacBook Air + DJI Mic Mini USB-C RX recipe (STUDIO_EVOLUTION_ROADMAP.md):
        # RX physical gain dial = +6, macOS Input Volume = 100% (1.00) -> -22.7 LUFS / -1.7 dBFS raw peak (zero clipping;
        # macOS does not apply iOS's +6 dB auto-boost). Auto-lock DJI USB input gain to 1.00!
        active_dji = next((i for i in snap["inputs"] if i["is_dji"]), None)
        if active_dji and active_dji.get("gain_settable") and (active_dji.get("gain") or 0.0) < 0.99:
            self.set_input_gain(active_dji["id"], 1.0)
            snap = self.snapshot()
        return snap


def probe_mic_level(device_name: str, ffmpeg_bin: str) -> dict[str, Any]:
    """Samples 0.55s from the selected macOS input device via AVFoundation and returns peak dB."""
    res = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-f",
            "avfoundation",
            "-i",
            f":{device_name}",
            "-t",
            "0.55",
            "-af",
            "astats",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=5,
    )
    out = (res.stderr or "") + "\n" + (res.stdout or "")
    peaks = [float(x) for x in re.findall(r"Peak level dB:\s*(-?\d+(?:\.\d+)?)", out)]
    best_peak = max(peaks) if peaks else None
    return {
        "device_name": device_name,
        "peak_db": round(best_peak, 1) if best_peak is not None else None,
        "signal_detected": best_peak is not None and best_peak > -75.0,
        "voice_level_strong": best_peak is not None and best_peak > -43.0,
    }


def choose_macos_folder_dialog(initial_dir: Optional[Path] = None) -> Optional[Path]:
    """Opens native macOS Finder 'Choose Folder' dialog on the user's desktop."""
    default_loc = ""
    if initial_dir and initial_dir.exists():
        safe = str(initial_dir).replace('"', '\\"')
        default_loc = f' default location (POSIX file "{safe}")'
    script = f'POSIX path of (choose folder with prompt "Select Script or Project Folder for Unison VO Studio:"{default_loc})'
    res = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, check=False)
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip()).expanduser().resolve()
    return None


class DirectAVFoundationRecorder:
    """Records uncompressed 48 kHz PCM directly from USB / CoreAudio mic via macOS AVFoundation."""

    def __init__(self, ffmpeg_finder: Callable[[], str]) -> None:
        self._find_ffmpeg = ffmpeg_finder
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._raw_wav: Optional[Path] = None
        self._meta: dict[str, Any] = {}

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, device_name: str, meta: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._stop_unlocked()
            ffmpeg_bin = self._find_ffmpeg()
            tf = tempfile.NamedTemporaryFile(prefix="unison_raw_", suffix=".wav", delete=False)
            tf.close()
            self._raw_wav = Path(tf.name)
            self._meta = dict(meta)
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-y",
                "-f",
                "avfoundation",
                "-i",
                f":{device_name}",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(self._raw_wav),
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            time.sleep(0.18)
            if self._proc.poll() is not None:
                err = (self._proc.stderr.read() if self._proc.stderr else b"").decode("utf-8", "replace")
                self._proc = None
                raise RuntimeError(f"AVFoundation capture failed for '{device_name}': {err[-300:]}")
            return {"status": "recording", "device_name": device_name}

    def _stop_unlocked(self) -> Optional[tuple[Path, dict[str, Any]]]:
        if not self._proc:
            return None
        proc = self._proc
        raw_wav = self._raw_wav
        meta = dict(self._meta)
        self._proc = None
        self._raw_wav = None
        self._meta = {}
        try:
            if proc.stdin:
                proc.stdin.write(b"q\n")
                proc.stdin.flush()
            proc.wait(timeout=2.5)
        except Exception:
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
        return (raw_wav, meta) if raw_wav else None

    def stop(self) -> tuple[Path, dict[str, Any]]:
        with self._lock:
            stopped = self._stop_unlocked()
        if not stopped:
            raise RuntimeError("No active recording in progress.")
        return stopped
