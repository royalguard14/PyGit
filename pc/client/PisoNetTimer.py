VERSION = "1.4.7"

# ================= IMPORTS =================
import socket, sys, threading, re, tkinter as tk, time, os, json, requests, subprocess, csv, io
from concurrent.futures import ThreadPoolExecutor, as_completed
from PIL import Image, ImageTk
import keyboard
import winreg, ctypes
from ctypes import POINTER, cast
from comtypes import CLSCTX_ALL
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
from datetime import datetime, timedelta
import pytz
import ntplib
import traceback



# ================= CONFIG =================
HOST = "0.0.0.0"
PORT = 5000
DISCOVERY_PORT = 5051

IMAGE_FOLDER = "C:/sufyan"
DETAIL_JSON = os.path.join(IMAGE_FOLDER, "detail.json")
LOG_DIR = os.path.join(IMAGE_FOLDER, "logs")
LOG_FILE = os.path.join(LOG_DIR, "pisonetimer.log")
LOG_LOCK = threading.RLock()

SLIDE_INTERVAL = 5
NODEMCU_IP = "192.168.1.23"
NODEMCU_PORT = 5001
NODEMCU_DISCOVERY_TIMEOUT = 0.50
NODEMCU_DISCOVERY_WORKERS = 16
COIN_REQUEST_TIMEOUT = 3.0
IP_NETWORK_PREFIX = "192.168.1."
IP_FIRST_HOST = 101
IP_LAST_HOST = 110

GOOGLE_SCRIPT_URL = "https://script.google.com/macros/s/AKfycbwfcdRSOKc52vxjNVnYuNSZVZOUWkrYTEtMnZbrXp5nEqdDT-wd4f37GUxl5ojXA1I9/exec"
TIMEZONE = pytz.timezone("Asia/Manila")

# Shop hours are loaded from sufyan/detail.json below.

# ================= CRASH RECOVERY =================
RECOVERY_FILE = os.path.join(IMAGE_FOLDER, "recovery.json")

def save_state():
    """Persist remaining time atomically so a watchdog restart cannot corrupt it."""
    try:
        write_recovery_file(max(0, int(remaining_seconds)))
    except Exception as e:
        try:
            write_log(f"Unable to save recovery state: {type(e).__name__}: {e}", "ERROR")
        except Exception:
            pass

def write_recovery_file(seconds):
    """Atomically write the local recovery countdown cache."""
    recovery_dir = os.path.dirname(RECOVERY_FILE)
    if recovery_dir:
        os.makedirs(recovery_dir, exist_ok=True)

    temp_file = RECOVERY_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump({"remaining": int(seconds)}, f)
        f.flush()
        os.fsync(f.fileno())

    os.replace(temp_file, RECOVERY_FILE)


def load_online_recovery():
    """Load watchdog-saved time after an automatic hang recovery; otherwise use online recovery."""
    global remaining_seconds

    # A watchdog restart is not a new customer session. Restore the last atomically
    # saved local countdown instead of resetting it or reusing the online sheet value.
    restart_marker = os.path.join(IMAGE_FOLDER, "watchdog_restart.flag")
    if os.path.isfile(restart_marker):
        try:
            with open(RECOVERY_FILE, "r", encoding="utf-8") as recovery_file:
                saved = json.load(recovery_file)
            value = saved.get("remaining", 0)
            if isinstance(value, bool):
                raise ValueError("Invalid saved remaining time")
            number = float(value)
            if not number.is_integer() or number < 0:
                raise ValueError(f"Invalid saved remaining time: {value!r}")
            with lock:
                remaining_seconds = int(number)
            write_log(
                f"Watchdog recovery restored local countdown: {remaining_seconds}s"
            )
            return
        except Exception as e:
            write_log(
                f"Watchdog recovery cache invalid; falling back to online recovery: "
                f"{type(e).__name__}: {e}",
                "WARN"
            )
        finally:
            try:
                os.remove(restart_marker)
            except OSError:
                pass

    # For a normal startup, never restore an old local value when online lookup fails.
    remaining_seconds = 0

    try:
        write_recovery_file(0)
    except Exception as e:
        write_log(
            f"Unable to reset local recovery file: {type(e).__name__}: {e}",
            "ERROR"
        )
        return

    pc_name = str(PC_NAME).strip().upper()
    if not re.fullmatch(r"PC(?:[1-9]|10)", pc_name):
        write_log(f"Invalid PcName for online recovery: {PC_NAME!r}", "ERROR")
        return

    try:
        response = requests.get(
            GOOGLE_SCRIPT_URL,
            params={"action": "recovery", "pc": pc_name},
            timeout=(5, 10)
        )
        response.raise_for_status()
        result = response.json()

        if result.get("status") != "OK":
            raise ValueError(result.get("message", "Google Apps Script returned an error"))

        if str(result.get("pc", "")).strip().upper() != pc_name:
            raise ValueError("Google Apps Script returned a different PC name")

        recovery_value = result.get("recovery", 0)
        if isinstance(recovery_value, bool):
            raise ValueError("Invalid recovery value")

        recovery_number = float(recovery_value)
        if not recovery_number.is_integer() or recovery_number < 0:
            raise ValueError(f"Invalid recovery seconds: {recovery_value!r}")

        recovery_seconds = int(recovery_number)

        # Persist successfully before making the time active in memory.
        write_recovery_file(recovery_seconds)
        with lock:
            remaining_seconds = recovery_seconds

        write_log(
            f"Online recovery loaded: pc={pc_name}; remaining={recovery_seconds}s"
        )

    except Exception as e:
        # Keep both memory and local cache at zero on lookup/validation failure.
        remaining_seconds = 0
        try:
            write_recovery_file(0)
        except Exception:
            pass
        write_log(
            f"Online recovery failed; starting at 0: {type(e).__name__}: {e}",
            "WARN"
        )

# ================= DYNAMIC BAN SOFTWARE =================
BAN_SOFTWARE_REFRESH_SECONDS = 30
BAN_SOFTWARE_SCAN_SECONDS = 3
_banned_software = set()
_banned_software_lock = threading.RLock()


def fetch_ban_software():
    """Read the global executable denylist from the Ban Software Google Sheet tab."""
    try:
        response = requests.get(
            GOOGLE_SCRIPT_URL,
            params={"action": "banSoftware"},
            timeout=(5, 10)
        )
        response.raise_for_status()
        result = response.json()

        if result.get("status") != "OK":
            raise ValueError(result.get("message", "Ban Software lookup failed"))

        entries = result.get("software", [])
        if not isinstance(entries, list):
            raise ValueError("Invalid Ban Software response: software must be a list")

        cleaned = set()
        for entry in entries:
            if not isinstance(entry, str):
                continue
            name = os.path.basename(entry.strip()).lower()
            if name and name.endswith(".exe") and name not in {".exe", "..exe"}:
                cleaned.add(name)

        with _banned_software_lock:
            previous = set(_banned_software)
            _banned_software.clear()
            _banned_software.update(cleaned)

        if cleaned != previous:
            write_log(
                "Ban Software list updated: " +
                (", ".join(sorted(cleaned)) if cleaned else "(empty)")
            )
        else:
            write_log(f"Ban Software list checked; {len(cleaned)} entries")

        return True

    except Exception as e:
        # Keep the last successfully downloaded list if a refresh fails.
        write_log(
            f"Ban Software refresh failed; retaining previous list: {type(e).__name__}: {e}",
            "WARN"
        )
        return False


def scan_and_stop_banned_software():
    with _banned_software_lock:
        banned = set(_banned_software)

    if not banned:
        return

    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        if result.returncode != 0:
            write_log(f"Ban Software tasklist failed: {result.stderr.strip()}", "WARN")
            return

        running = set()
        for row in csv.reader(io.StringIO(result.stdout)):
            if row:
                image_name = os.path.basename(row[0].strip()).lower()
                if image_name in banned:
                    running.add(image_name)

        for image_name in sorted(running):
            stopped = subprocess.run(
                ["taskkill", "/F", "/IM", image_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
            if stopped.returncode == 0:
                write_log(f"Blocked banned software process: {image_name}", "WARN")
            else:
                write_log(
                    f"Unable to stop banned software {image_name}: "
                    f"{stopped.stderr.strip() or stopped.stdout.strip()}",
                    "WARN"
                )

    except Exception as e:
        write_log(
            f"Ban Software scan error: {type(e).__name__}: {e}",
            "ERROR"
        )


def ban_software_monitor():
    """Refresh the online list periodically and terminate matching processes."""
    last_refresh = 0.0

    while True:
        now = time.monotonic()
        if now - last_refresh >= BAN_SOFTWARE_REFRESH_SECONDS:
            fetch_ban_software()
            last_refresh = time.monotonic()

        scan_and_stop_banned_software()
        time.sleep(BAN_SOFTWARE_SCAN_SECONDS)


# ================= SINGLE INSTANCE =================
_instance_lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    _instance_lock.bind(("127.0.0.1", 45678))
except:
    sys.exit(0)

# ================= GLOBALS =================
remaining_seconds = 0
lock = threading.Lock()
overlay = None
overlay_active = False
slide_index = 0
images = []
coin_receiving = False
coin_requesting = False
nodemcu_ip = NODEMCU_IP
nodemcu_active_pc = None
node_socket = None
node_lock = threading.Lock()
coin_window_seconds = 10
coin_window_remaining = 0
coin_window_running = False
coin_window_deadline = 0.0
coin_window_label = None
coin_progress_canvas = None
coin_window_frame = None
coin_window_visible = False
status_label = None
remaining_time_label = None
remaining_time_window = None
remaining_insert_coin_button = None
remaining_timer_blink_state = False
STATUS_FLASH_MS = 2500
overlay_clock_label = None
_last_overlay_reason = None

# ================= TIME =================
def get_ntp_time():
    try:
        client = ntplib.NTPClient()
        res = client.request("pool.ntp.org", version=3)
        return datetime.fromtimestamp(res.tx_time, TIMEZONE)
    except:
        return datetime.now(TIMEZONE)


def is_time_tampered():
    try:
        ntp = get_ntp_time()
        sys_time = datetime.now(TIMEZONE)
        return abs((ntp - sys_time).total_seconds()) > 120
    except:
        return False


def get_shop_status():
    now = get_ntp_time()

    if is_time_tampered():
        return "TAMPERED", now

    current = now.hour * 60 + now.minute

    # Opening time is intentionally not enforced.
    # The PC may be started at any time. Only closing time from detail.json matters.
    try:
        close_hour, close_minute = map(int, str(SHOP_TIME_CLOSE).split(":", 1))
        close_time = close_hour * 60 + close_minute
    except:
        close_time = 24 * 60

    if current >= close_time:
        return "CLOSED_AFTER", now

    return "OPEN", now

# ================= PC NAME =================
def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((NODEMCU_IP, NODEMCU_PORT))
        return s.getsockname()[0]
    finally:
        s.close()


def get_pc_name():
    """Map this client's fixed LAN IPv4 address to its PC name."""
    ip = get_local_ip()

    if not ip.startswith(IP_NETWORK_PREFIX):
        raise RuntimeError(
            f"Client IP {ip!r} is outside the expected network "
            f"{IP_NETWORK_PREFIX}101-{IP_NETWORK_PREFIX}110"
        )

    last_octet = int(ip.rsplit(".", 1)[1])
    if not IP_FIRST_HOST <= last_octet <= IP_LAST_HOST:
        raise RuntimeError(
            f"Client IP {ip!r} is outside the assigned PC range "
            f"{IP_NETWORK_PREFIX}{IP_FIRST_HOST}-{IP_NETWORK_PREFIX}{IP_LAST_HOST}"
        )

    return f"PC{last_octet - 100}"

PC_NAME = get_pc_name()

# ================= LOAD CONFIG =================
if os.path.exists(DETAIL_JSON):
    with open(DETAIL_JSON) as f:
        data = json.load(f)
else:
    data = {}

PISONET_NAME = data.get("pisonetName", "PisoNet")
SHOP_TIME_OPEN = data.get("time_open", "00:00")
SHOP_TIME_CLOSE = data.get("time_close", "24:00")

# Recovery storage is configurable per PC through detail.json.
RECOVERY_FILE = os.path.expandvars(
    os.path.normpath(
        data.get("RECOVERY_FILE", os.path.join(IMAGE_FOLDER, "recovery.json"))
    )
)
try:
    recovery_dir = os.path.dirname(RECOVERY_FILE)
    if recovery_dir:
        os.makedirs(recovery_dir, exist_ok=True)
    if not os.path.exists(RECOVERY_FILE):
        with open(RECOVERY_FILE, "w") as f:
            json.dump({"remaining": 0}, f)
except:
    pass

# ================= LOAD IMAGES =================
if os.path.exists(IMAGE_FOLDER):
    for f in os.listdir(IMAGE_FOLDER):
        if f.lower().endswith((".png", ".jpg", ".jpeg")):
            images.append(os.path.join(IMAGE_FOLDER, f))

# ================= AUDIO =================
def mute():
    try:
        dev = AudioUtilities.GetSpeakers()
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(iface, POINTER(IAudioEndpointVolume))
        vol.SetMute(1, None)
    except:
        pass

def unmute():
    try:
        dev = AudioUtilities.GetSpeakers()
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(iface, POINTER(IAudioEndpointVolume))
        vol.SetMute(0, None)
    except:
        pass

# ================= INPUT =================
BLOCK_KEYS = ["tab", "esc", "windows", "alt"]

def lock_input():
    for k in BLOCK_KEYS:
        try:
            keyboard.block_key(k)
        except:
            pass

def unlock_input():
    for k in BLOCK_KEYS:
        try:
            keyboard.unblock_key(k)
        except:
            pass

# ================= COIN RECEIVER =================
def get_nodemcu_status():
    global nodemcu_ip

    last_error = None

    # Fixed NodeMCU address. Log the actual TCP/response result so we can
    # see why a STATUS check fails instead of hiding the error.
    for attempt in range(1, 4):
        sock = None
        try:
            print(
                f"[PYGIT] STATUS check {attempt}/3 -> "
                f"{NODEMCU_IP}:{NODEMCU_PORT}",
                flush=True
            )

            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2.0)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.connect((NODEMCU_IP, NODEMCU_PORT))

            print("[PYGIT] STATUS TCP connected", flush=True)

            sock.sendall(b"STATUS\n")

            # TCP is a stream. One recv() is NOT guaranteed to contain the
            # complete NodeMCU response, so keep reading until the newline.
            response_buffer = b""
            while b"\n" not in response_buffer:
                chunk = sock.recv(256)
                if not chunk:
                    break
                response_buffer += chunk

            response = response_buffer.decode("utf-8", errors="ignore").strip()

            print(
                f"[PYGIT] STATUS response: {response!r}",
                flush=True
            )

            if response.startswith("NODEMCU|"):
                # Accept the normal response:
                #   NODEMCU|192.168.1.23|NONE
                # and also tolerate ESP8266 TCP framing where the final
                # separator/line ending is missing:
                #   NODEMCU|192.168.1.23
                #   NODEMCU|192.168.1.23NONE
                payload = response[len("NODEMCU|"):].strip()

                if payload == NODEMCU_IP:
                    active_pc = "NONE"
                elif payload.startswith(NODEMCU_IP):
                    suffix = payload[len(NODEMCU_IP):].strip()
                    if suffix.startswith("|"):
                        suffix = suffix[1:].strip()
                    active_pc = suffix or "NONE"
                else:
                    parts = response.split("|", 2)
                    if len(parts) >= 2 and parts[1].strip() == NODEMCU_IP:
                        active_pc = parts[2].strip() if len(parts) >= 3 else "NONE"
                        active_pc = active_pc or "NONE"
                    else:
                        last_error = "Invalid NodeMCU STATUS response format"
                        continue

                nodemcu_ip = NODEMCU_IP
                return NODEMCU_IP, active_pc
            else:
                last_error = "Unexpected NodeMCU STATUS response"

        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            print(f"[PYGIT] STATUS ERROR: {last_error}", flush=True)

        finally:
            if sock:
                try:
                    sock.close()
                except OSError:
                    pass

        time.sleep(0.2)

    print(
        f"[PYGIT] NodeMCU STATUS FAILED: {last_error}",
        flush=True
    )
    return None, None
def request_nodemcu():
    """Claim the NodeMCU with a short-lived control connection."""
    global nodemcu_ip, nodemcu_active_pc

    sock = None

    try:
        local_ip = get_local_ip()
        found = NODEMCU_IP

        print(
            f"[PYGIT] Connecting to NodeMCU {found}:{NODEMCU_PORT} "
            f"from {local_ip}:{PORT}",
            flush=True
        )

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(COIN_REQUEST_TIMEOUT)
        sock.connect((found, NODEMCU_PORT))

        request = f"REQUEST|{PC_NAME}|{local_ip}|{PORT}\n"
        sock.sendall(request.encode("utf-8"))

        response_buffer = b""
        response_deadline = time.time() + COIN_REQUEST_TIMEOUT

        while b"\n" not in response_buffer and time.time() < response_deadline:
            try:
                chunk = sock.recv(256)
            except socket.timeout:
                continue

            if not chunk:
                break

            response_buffer += chunk

        response = response_buffer.decode("utf-8", errors="ignore").strip()
        print(f"[PYGIT] REQUEST response: {response!r}", flush=True)

        if response.startswith("ACCEPTED|"):
            nodemcu_ip = found
            nodemcu_active_pc = PC_NAME
            return True

        if response.startswith("REJECTED|"):
            print(f"[PYGIT] NodeMCU rejected REQUEST: {response}", flush=True)
            parts = response.split("|")
            if len(parts) >= 3 and parts[1] == "ACTIVE":
                nodemcu_active_pc = parts[2].strip() or None

        return False

    except OSError as e:
        print(f"[PYGIT] REQUEST ERROR: {type(e).__name__}: {e}", flush=True)
        return False

    finally:
        if sock:
            try:
                sock.close()
            except OSError:
                pass

def _widget_alive(widget):
    try:
        return widget is not None and bool(widget.winfo_exists())
    except tk.TclError:
        return False
    except Exception:
        return False


def release_from_nodemcu():
    global coin_receiving, coin_window_running, coin_window_remaining, nodemcu_active_pc

    sock = None

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(COIN_REQUEST_TIMEOUT)
        sock.connect((NODEMCU_IP, NODEMCU_PORT))

        sock.sendall(f"RELEASE|{PC_NAME}\n".encode("utf-8"))

        response_buffer = b""
        deadline = time.time() + COIN_REQUEST_TIMEOUT

        while b"\n" not in response_buffer and time.time() < deadline:
            try:
                chunk = sock.recv(128)
            except socket.timeout:
                break
            if not chunk:
                break
            response_buffer += chunk

        response = response_buffer.decode("utf-8", errors="ignore").strip()
        print(f"[PYGIT] RELEASE response: {response!r}", flush=True)

    except OSError as e:
        print(f"[PYGIT] RELEASE ERROR: {type(e).__name__}: {e}", flush=True)

    finally:
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    coin_receiving = False
    coin_window_running = False
    coin_window_remaining = 0
    nodemcu_active_pc = None

    try:
        root.after(0, lambda: insert_coin_button.config(
            text="Insert Coin",
            state="normal"
        ) if _widget_alive(insert_coin_button) else None)
        root.after(0, lambda: status_label.config(text="") if _widget_alive(status_label) else None)
    except Exception:
        pass

def live_nodemcu_loop():
    """No background NodeMCU polling.

    NodeMCU communication starts only when the user presses Insert Coin.
    The REQUEST connection becomes the live control channel while receiving.
    """
    return

def set_nodemcu_status(message):
    print(f"[PYGIT] {message}", flush=True)
    if status_label is None:
        return
    try:
        root.after(0, lambda: status_label.config(text=message))
    except Exception:
        pass

def flash_nodemcu_status(message):
    print(f"[PYGIT] {message}", flush=True)
    if status_label is None:
        return
    try:
        def show():
            status_label.config(text=message)
            status_label.place(relx=0.02, rely=0.96, anchor="sw")
            root.after(STATUS_FLASH_MS, lambda: status_label.config(text=""))
        root.after(0, show)
    except Exception:
        pass


def update_coin_window_display():
    if not coin_window_visible:
        return
    if coin_window_label is None or coin_progress_canvas is None:
        return
    try:
        if not coin_window_label.winfo_exists() or not coin_progress_canvas.winfo_exists():
            return
    except tk.TclError:
        return

    remaining = max(0.0, coin_window_deadline - time.monotonic())
    ratio = min(1.0, remaining / float(coin_window_seconds))

    if remaining > 0 and coin_receiving:
        coin_window_label.config(text=f"INSERT COIN • {remaining:.1f}s")
        coin_window_label.place(relx=0.5, rely=0.50, anchor="center")

        coin_progress_canvas.place(relx=0.5, rely=0.57, anchor="center")
        coin_progress_canvas.delete("all")

        width = 600
        height = 30
        fill_width = int(width * ratio)

        coin_progress_canvas.create_rectangle(
            0, 0, width, height,
            fill="white",
            outline="white",
            width=2
        )
        if fill_width > 0:
            coin_progress_canvas.create_rectangle(
                0, 0, fill_width, height,
                fill="#22c55e",
                outline="#22c55e"
            )
    else:
        coin_window_label.place_forget()
        coin_progress_canvas.place_forget()


def start_coin_window():
    global coin_window_running, coin_window_remaining, coin_window_deadline, coin_window_visible

    coin_window_running = True
    coin_window_remaining = coin_window_seconds
    coin_window_deadline = time.monotonic() + coin_window_seconds
    coin_window_visible = True


def reset_coin_window():
    global coin_window_running, coin_window_remaining, coin_window_deadline, coin_window_visible

    if coin_receiving:
        coin_window_running = True
        coin_window_remaining = coin_window_seconds
        coin_window_deadline = time.monotonic() + coin_window_seconds
        # Keep the timer active, but do not force the UI visible while
        # receiving if it was intentionally hidden.
        if coin_window_visible:
            update_coin_window_display()


def stop_coin_window():
    global coin_window_running, coin_window_remaining, coin_window_deadline, coin_window_visible

    coin_window_running = False
    coin_window_remaining = 0
    coin_window_deadline = 0.0
    coin_window_visible = False

    # Hide both immediately on STOP.
    try:
        if coin_window_label is not None:
            coin_window_label.place_forget()
        if coin_progress_canvas is not None:
            coin_progress_canvas.place_forget()
    except Exception:
        pass


def coin_window_loop():
    global coin_receiving, coin_window_running, coin_window_remaining

    while True:
        time.sleep(0.05)

        if not coin_window_running or not coin_receiving:
            continue

        remaining = max(0.0, coin_window_deadline - time.monotonic())
        coin_window_remaining = int(remaining + 0.999)

        if remaining <= 0:
            coin_window_remaining = 0
            coin_window_running = False
            coin_receiving = False

            root.after(0, lambda: insert_coin_button.config(
                text="Releasing...",
                state="disabled"
            ) if _widget_alive(insert_coin_button) else None)

            root.after(0, lambda: coin_window_label.place_forget() if _widget_alive(coin_window_label) else None)
            root.after(0, lambda: coin_progress_canvas.place_forget() if _widget_alive(coin_progress_canvas) else None)

            threading.Thread(
                target=release_from_nodemcu,
                daemon=True
            ).start()
        else:
            # Only schedule one UI update at a time. The old version queued
            # hundreds of root.after() callbacks and caused lag/freezing.
            root.after(0, update_coin_window_display)


def receive_coin_from_nodemcu(minutes):
    global remaining_seconds

    if not coin_receiving:
        return

    with lock:
        remaining_seconds += minutes * 60
        save_state()

    threading.Thread(
        target=log_to_google,
        args=(minutes,),
        daemon=True
    ).start()

    # Show the 10-second countdown/progress bar after a coin is received.
    # It stays hidden while waiting for the first coin.
    global coin_window_visible
    coin_window_visible = True
    reset_coin_window()


def handle_coin_receiver_connection(conn):
    """Receive direct PisoNetTimer messages such as PC1:+10."""
    global coin_receiving

    try:
        conn.settimeout(None)
        buffer = ""

        while True:
            data = conn.recv(1024)
            if not data:
                break

            buffer += data.decode("utf-8", errors="ignore")

            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.strip()

                if not line:
                    continue

                # Direct NodeMCU coin protocol: PC_NAME:+minutes
                m = re.match(rf"^{re.escape(PC_NAME)}:(\+|\-)(\d+)$", line, re.I)
                if m:
                    print(f"[PYGIT] COIN RECEIVED FROM COINSLOT: {line!r}", flush=True)
                    sign, minutes = m.groups()
                    minutes = int(minutes)

                    if sign == "+":
                        receive_coin_from_nodemcu(minutes)

                    try:
                        conn.sendall(b"OK\n")
                    except OSError:
                        pass
                    continue

                # Ignore unrelated data on the same timer port.
                try:
                    conn.sendall(b"ERROR\n")
                except OSError:
                    pass

    except OSError:
        pass


def request_receiving():
    global coin_requesting, coin_receiving, coin_window_running, coin_window_remaining, coin_window_deadline, coin_window_visible

    print(f"[PYGIT] Insert Coin clicked by {PC_NAME}", flush=True)

    try:
        accepted = request_nodemcu()
    except Exception as e:
        print(f"[PYGIT] Insert Coin ERROR: {type(e).__name__}: {e}", flush=True)
        flash_nodemcu_status(f"ERROR: {type(e).__name__}: {e}")
        accepted = False

    if accepted:
        coin_receiving = True
        coin_requesting = False

        # Start the 10-second timeout and show the countdown/progress bar.
        coin_window_running = True
        coin_window_remaining = coin_window_seconds
        coin_window_deadline = time.monotonic() + coin_window_seconds
        coin_window_visible = True

        root.after(0, update_coin_window_display)

        root.after(0, lambda: insert_coin_button.config(
            text="STOP RECEIVING",
            state="normal"
        ))

        print(
            f"[PYGIT] NodeMCU claimed successfully by {PC_NAME}. "
            f"Waiting for coin on GPIO12.",
            flush=True
        )
        return

    coin_receiving = False
    coin_requesting = False

    if nodemcu_active_pc and nodemcu_active_pc not in ("NONE", "", PC_NAME):
        flash_nodemcu_status(f"{nodemcu_active_pc} is connected")
    else:
        flash_nodemcu_status(f"Cannot connect/claim NodeMCU at {NODEMCU_IP}:{NODEMCU_PORT}")

    root.after(0, lambda: insert_coin_button.config(
        text="Insert Coin",
        state="normal"
    ) if _widget_alive(insert_coin_button) else None)


def toggle_coin_receiving():
    global coin_requesting, coin_receiving

    if coin_receiving:
        coin_receiving = False
        stop_coin_window()
        threading.Thread(target=release_from_nodemcu, daemon=True).start()

        insert_coin_button.config(
            text="Insert Coin",
            state="normal"
        )
        return

    if coin_requesting:
        return

    coin_requesting = True
    insert_coin_button.config(text="Connecting...", state="disabled")
    threading.Thread(target=request_receiving, daemon=True).start()


def handle_coin_socket(conn):
    handle_coin_receiver_connection(conn)


# ================= LOGGING =================
def write_log(message, level="INFO"):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        stamp = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{stamp}] [{level}] [{PC_NAME}] {message}"
        with LOG_LOCK:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except:
        pass

def log_to_google(minutes):
    ip = get_local_ip()
    try:
        requests.post(
            GOOGLE_SCRIPT_URL,
            json={"pc": PC_NAME, "minutes": minutes, "source": "Client", "ip":ip},
            timeout=5
        )
        write_log(f"Google log sent: minutes={minutes}, ip={ip}")
    except Exception as e:
        write_log(f"Google log failed: {type(e).__name__}: {e}", "WARN")

# ================= OVERLAY =================
def show_overlay():
    global overlay, overlay_active, slide_index, insert_coin_button, status_label, coin_window_label, coin_progress_canvas, coin_window_frame

    if overlay_active:
        return

    overlay_active = True

    overlay = tk.Toplevel()
    overlay.attributes("-fullscreen", True)
    overlay.overrideredirect(True)
    overlay.attributes("-topmost", True)

    # Live Philippine clock at the top-center of the overlay.
    global overlay_clock_label
    overlay_clock_label = tk.Label(
        overlay,
        text="",
        font=("Arial", 30, "bold"),
        bg="black",
        fg="white",
        padx=18,
        pady=6
    )
    overlay_clock_label.place(relx=0.5, rely=0.025, anchor="n")

    def update_overlay_clock():
        if not _widget_alive(overlay_clock_label):
            return
        overlay_clock_label.config(
            text=datetime.now(TIMEZONE).strftime("%I:%M:%S %p")
        )
        overlay.after(1000, update_overlay_clock)

    update_overlay_clock()

    canvas = tk.Canvas(overlay)
    canvas.pack(fill="both", expand=True)

    overlay.configure(cursor="arrow")

    def insert_coin():
        toggle_coin_receiving()

    insert_coin_button = tk.Button(
        overlay,
        text="INSERT COIN",
        command=insert_coin,
        font=("Arial", 24, "bold"),
        padx=48,
        pady=16,
        cursor="hand2",
        state="normal",
        bg="#22c55e",
        fg="white",
        activebackground="#16a34a",
        activeforeground="white",
        relief="raised",
        bd=4,
        highlightthickness=2,
        highlightbackground="white"
    )
    insert_coin_button.place(relx=0.5, rely=0.90, anchor="center")

    coin_window_label = tk.Label(
        overlay,
        text="",
        font=("Arial", 18, "bold"),
        bg="black",
        fg="white",
        padx=18,
        pady=6
    )
    coin_window_label.place_forget()

    coin_progress_canvas = tk.Canvas(
        overlay,
        width=600,
        height=30,
        bg="black",
        highlightthickness=2,
        highlightbackground="white"
    )
    coin_progress_canvas.place_forget()

    # Keep references for the coin receiver functions.
    globals()["insert_coin_button"] = insert_coin_button
    globals()["coin_window_label"] = coin_window_label
    globals()["coin_progress_canvas"] = coin_progress_canvas
    globals()["status_label"] = status_label
    def slide():
        global slide_index
        canvas.delete("all")

        if images:
            try:
                img = Image.open(images[slide_index]).resize((overlay.winfo_screenwidth(), overlay.winfo_screenheight()))
                photo = ImageTk.PhotoImage(img)
                canvas.image = photo
                canvas.create_image(0, 0, image=photo, anchor="nw")
                slide_index = (slide_index + 1) % len(images)
            except:
                pass

        # PC name badge at the top-left, with PC name centered inside
        font = ("Arial", 64, "bold")
        x = 35
        y = 30

        # Match the shop-info badge size.
        badge_w = 430
        badge_h = 150
        badge_x1 = x
        badge_y1 = y
        badge_x2 = x + badge_w
        badge_y2 = y + badge_h
        r = 28

        # Use a single rounded rectangle shape built from a polygon.
        # This avoids the separate visible circles caused by overlapping ovals.
        points = [
            badge_x1 + r, badge_y1,
            badge_x2 - r, badge_y1,
            badge_x2, badge_y1 + r,
            badge_x2, badge_y2 - r,
            badge_x2 - r, badge_y2,
            badge_x1 + r, badge_y2,
            badge_x1, badge_y2 - r,
            badge_x1, badge_y1 + r
        ]

        canvas.create_polygon(
            points,
            fill="white",
            outline="black",
            width=3,
            stipple="gray25"
        )

        # Subtle decorative accent on the left
        canvas.create_line(
            badge_x1 + 18, badge_y1 + 20,
            badge_x1 + 18, badge_y2 - 20,
            fill="black",
            width=5
        )

        # PC name centered inside the badge
        center_x = (badge_x1 + badge_x2) // 2 + 10
        center_y = (badge_y1 + badge_y2) // 2

        stroke = 3
        for dx, dy in [(-stroke, -stroke), (0, -stroke), (stroke, -stroke),
                       (-stroke, 0),                    (stroke, 0),
                       (-stroke, stroke),  (0, stroke),  (stroke, stroke)]:
            canvas.create_text(
                center_x + dx, center_y + dy,
                text=PC_NAME, fill="black", font=font, anchor="center"
            )

        canvas.create_text(
            center_x, center_y,
            text=PC_NAME, fill="white", font=font, anchor="center"
        )

        # Shop information badge at the top-right.
        def format_shop_time(value):
            try:
                hour, minute = map(int, value.split(":"))
                suffix = "AM" if hour < 12 else "PM"
                hour12 = hour % 12 or 12
                return f"{hour12}:{minute:02d} {suffix}"
            except:
                return value

        shop_open = format_shop_time(SHOP_TIME_OPEN)
        shop_close = format_shop_time(SHOP_TIME_CLOSE)

        shop_x2 = overlay.winfo_screenwidth() - 35
        shop_x1 = shop_x2 - 430
        shop_y1 = 30
        shop_y2 = 180
        shop_r = 24

        shop_points = [
            shop_x1 + shop_r, shop_y1,
            shop_x2 - shop_r, shop_y1,
            shop_x2, shop_y1 + shop_r,
            shop_x2, shop_y2 - shop_r,
            shop_x2 - shop_r, shop_y2,
            shop_x1 + shop_r, shop_y2,
            shop_x1, shop_y2 - shop_r,
            shop_x1, shop_y1 + shop_r
        ]

        canvas.create_polygon(
            shop_points,
            fill="white",
            outline="black",
            width=3,
            stipple="gray25"
        )

        canvas.create_line(
            shop_x1 + 18, shop_y1 + 18,
            shop_x1 + 18, shop_y2 - 18,
            fill="black",
            width=5
        )

        shop_center_x = (shop_x1 + shop_x2) // 2 + 8

        def stroked_text(x, y, text, font, fill="white", stroke="black", width=3):
            for dx, dy in [
                (-width, -width), (0, -width), (width, -width),
                (-width, 0),                 (width, 0),
                (-width, width),  (0, width),  (width, width)
            ]:
                canvas.create_text(
                    x + dx, y + dy,
                    text=text,
                    fill=stroke,
                    font=font,
                    anchor="center"
                )
            canvas.create_text(
                x, y,
                text=text,
                fill=fill,
                font=font,
                anchor="center"
            )

        stroked_text(
            shop_center_x, shop_y1 + 48,
            PISONET_NAME,
            ("Arial", 34, "bold"),
            width=3
        )
        stroked_text(
            shop_center_x, shop_y1 + 92,
            f"{shop_open} - {shop_close}",
            ("Arial", 24, "bold"),
            width=2
        )
        stroked_text(
            shop_center_x, shop_y1 + 126,
            "SHOP TIME",
            ("Arial", 15, "bold"),
            width=2
        )

        overlay.after(SLIDE_INTERVAL * 1000, slide)

    slide()
    lock_input()
    mute()


def hide_overlay():
    global overlay, overlay_active, overlay_clock_label

    if overlay:
        overlay.destroy()

    overlay = None
    overlay_clock_label = None
    overlay_active = False
    unlock_input()
    unmute()


def update_remaining_time_display():
    """Show remaining PC usage time outside the overlay, at the top-right."""
    global remaining_time_window, remaining_time_label, remaining_insert_coin_button, insert_coin_button

    with lock:
        total = max(0, int(remaining_seconds))

    if total <= 0:
        if remaining_time_window is not None:
            try:
                remaining_time_window.destroy()
            except tk.TclError:
                pass
            remaining_time_window = None
            remaining_time_label = None
        return

    if remaining_time_window is None or not _widget_alive(remaining_time_window):
        remaining_time_window = tk.Toplevel(root)
        remaining_time_window.overrideredirect(True)
        remaining_time_window.attributes("-topmost", True)
        remaining_time_window.configure(bg="black")

        # Remove the timer window from the Windows taskbar.
        try:
            hwnd = remaining_time_window.winfo_id()
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        except Exception:
            pass

        remaining_time_label = tk.Label(
            remaining_time_window,
            text="00:00:00",
            font=("Arial", 16, "bold"),
            bg="black",
            fg="green",
            padx=8,
            pady=4
        )
        remaining_time_label.pack()

        # Allow the player to move the timer anywhere by dragging it.
        def start_timer_drag(event):
            remaining_time_window._drag_x = event.x
            remaining_time_window._drag_y = event.y

        def move_timer_drag(event):
            x = remaining_time_window.winfo_x() + event.x - remaining_time_window._drag_x
            y = remaining_time_window.winfo_y() + event.y - remaining_time_window._drag_y
            remaining_time_window.geometry(f"+{x}+{y}")
            remaining_time_window._user_moved = True

        remaining_time_label.bind("<ButtonPress-1>", start_timer_drag)
        remaining_time_label.bind("<B1-Motion>", move_timer_drag)

        remaining_insert_coin_button = tk.Button(
            remaining_time_window,
            text="INSERT COIN",
            command=toggle_coin_receiving,
            font=("Arial", 13, "bold"),
            padx=18,
            pady=6,
            cursor="hand2",
            bg="#22c55e",
            fg="white",
            activebackground="#16a34a",
            activeforeground="white",
            relief="raised",
            bd=3,
            highlightthickness=1,
            highlightbackground="white"
        )
        remaining_insert_coin_button.pack(pady=(0, 7))
        insert_coin_button = remaining_insert_coin_button

    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    remaining_time_label.config(
        text=f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    )

    global remaining_timer_blink_state
    if total <= 60:
        remaining_timer_blink_state = not remaining_timer_blink_state
        remaining_time_label.config(
            fg="red" if remaining_timer_blink_state else "black"
        )
    else:
        remaining_timer_blink_state = False
        remaining_time_label.config(fg="green")

    # Keep the player's chosen timer position instead of resetting it every update.
    if not hasattr(remaining_time_window, "_user_moved"):
        screen_width = root.winfo_screenwidth()
        screen_height = root.winfo_screenheight()
        remaining_time_window.update_idletasks()
        window_width = remaining_time_window.winfo_width()
        window_height = remaining_time_window.winfo_height()

        # Initial position: bottom-right, just above the Windows taskbar.
        taskbar_offset = 55
        remaining_time_window.geometry(
            f"+{screen_width - window_width - 20}+{screen_height - window_height - taskbar_offset}"
        )

# ================= TIMER =================
# Cache shop status so the Tkinter main thread is never blocked by an NTP
# network request while the coin countdown/progress bar is animating.
_cached_shop_status = "OPEN"

def refresh_shop_status():
    global _cached_shop_status
    try:
        status, _ = get_shop_status()
        _cached_shop_status = status
    except Exception:
        pass
    root.after(30000, refresh_shop_status)

WATCHDOG_HEARTBEAT_DIR = LOG_DIR

def write_watchdog_heartbeat(component):
    """Atomically refresh this component's heartbeat for the Windows service."""
    try:
        os.makedirs(WATCHDOG_HEARTBEAT_DIR, exist_ok=True)
        heartbeat_path = os.path.join(
            WATCHDOG_HEARTBEAT_DIR, f"{component}.heartbeat"
        )
        temp_path = heartbeat_path + ".tmp"
        with open(temp_path, "w", encoding="ascii") as heartbeat:
            heartbeat.write(str(time.time()))
            heartbeat.flush()
            os.fsync(heartbeat.fileno())
        os.replace(temp_path, heartbeat_path)
    except Exception:
        # The service treats a missing/stale heartbeat as an unhealthy client.
        pass


def countdown():
    global remaining_seconds
    while True:
        time.sleep(1)
        with lock:
            if remaining_seconds > 0:
                remaining_seconds -= 1
                save_state()

        # Updated only after the countdown loop completes its work.
        write_watchdog_heartbeat("countdown")


# ================= LAN BROADCAST COMMANDS =================
def apply_broadcast_command(command):
    global remaining_seconds

    command = command.strip()

    m = re.match(r"^all:(\+|-)(\d+)$", command, re.I)
    if m:
        sign, minutes = m.groups()
        minutes = int(minutes)

        status, _ = get_shop_status()
        if status == "TAMPERED":
            return

        with lock:
            if sign == "+":
                remaining_seconds += minutes * 60
            else:
                remaining_seconds = max(0, remaining_seconds - minutes * 60)
            save_state()

        write_log(f"Broadcast command: {command}; remaining={remaining_seconds}s")
        threading.Thread(
            target=log_to_google,
            args=(minutes,),
            daemon=True
        ).start()
        return

    if command.lower() == "all:shutdown":
        write_log("Broadcast shutdown command received")
        os.system("shutdown /s /t 1")
        return

    if command.lower() == "all:restart":
        write_log("Broadcast restart command received")
        os.system("shutdown /r /t 1")
        return


def broadcast_server():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((HOST, DISCOVERY_PORT))
        print(
            f"[PYGIT] BROADCAST SERVER listening on UDP {HOST}:{DISCOVERY_PORT}",
            flush=True
        )

        while True:
            data, addr = sock.recvfrom(1024)
            command = data.decode("utf-8", errors="ignore").strip()
            if command.lower().startswith("all:"):
                print(
                    f"[PYGIT] BROADCAST command from {addr[0]}: {command!r}",
                    flush=True
                )
                apply_broadcast_command(command)
    except OSError as e:
        print(
            f"[PYGIT] BROADCAST SERVER ERROR: {type(e).__name__}: {e}",
            flush=True
        )
    finally:
        try:
            sock.close()
        except:
            pass

# ================= UNINSTALL =================
def start_uninstall():
    helper = os.path.join(IMAGE_FOLDER, "uninstall_helper.exe")
    if not os.path.exists(helper):
        write_log("Uninstall helper not found", "ERROR")
        return
    try:
        subprocess.Popen(
            [helper, str(os.getpid()), IMAGE_FOLDER],
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
            close_fds=True
        )
        write_log("Uninstall helper started")
    except Exception as e:
        write_log(f"Unable to start uninstall helper: {type(e).__name__}: {e}", "ERROR")

# ================= SERVER =================
def handle_client(conn, addr):
    global remaining_seconds

    try:
        data = conn.recv(1024).decode().strip()

        m = re.match(rf"^{re.escape(PC_NAME)}:(\\+|\\-)(\\d+)$", data, re.I)

        if m:
            sign, minutes = m.groups()
            minutes = int(minutes)

            status, _ = get_shop_status()

            if status == "TAMPERED":
                conn.sendall(b"BLOCKED")
                return

            if status != "OPEN":
                conn.sendall(b"SHOP CLOSED")
                return

            with lock:
                if sign == "+":
                    remaining_seconds += minutes * 60
                else:
                    remaining_seconds = max(0, remaining_seconds - minutes * 60)

                save_state()

            write_log(f"Direct command: {data}; remaining={remaining_seconds}s")
            threading.Thread(target=log_to_google, args=(minutes,), daemon=True).start()

            conn.sendall(b"OK")
            return

        if data.lower() == f"{PC_NAME.lower()}:shutdown":
            write_log("Shutdown command received")
            conn.sendall(b"SHUTDOWN")
            os.system("shutdown /s /t 1")
            return

        if data.lower() == f"{PC_NAME.lower()}:restart":
            write_log("Restart command received")
            conn.sendall(b"RESTART")
            os.system("shutdown /r /t 1")
            return

        if data.lower() == f"{PC_NAME.lower()}:uninstall":
            write_log("Uninstall command received")
            conn.sendall(b"UNINSTALL")
            start_uninstall()
            return

        conn.sendall(b"ERROR")

    except Exception:
        traceback.print_exc()
    finally:
        conn.close()

# ================= SERVER =================
def server():
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((HOST, PORT))
        s.listen(5)
        print(f"[PYGIT] COIN SERVER listening on {HOST}:{PORT}", flush=True)
    except OSError as e:
        print(f"[PYGIT] COIN SERVER ERROR on {HOST}:{PORT}: {type(e).__name__}: {e}", flush=True)
        return

    while True:
        try:
            c, a = s.accept()
            print(f"[PYGIT] COIN SERVER connection from {a[0]}:{a[1]}", flush=True)
            threading.Thread(target=handle_coin_receiver_connection, args=(c,), daemon=True).start()
        except OSError as e:
            print(f"[PYGIT] COIN SERVER accept ERROR: {type(e).__name__}: {e}", flush=True)
            break

# ================= RECOVERY LOAD =================
load_online_recovery()

# ================= START =================
threading.Thread(target=server, daemon=True).start()
threading.Thread(target=broadcast_server, daemon=True).start()
threading.Thread(target=countdown, daemon=True).start()
threading.Thread(target=ban_software_monitor, daemon=True).start()
threading.Thread(target=coin_window_loop, daemon=True).start()
write_log(f"PisoNetTimer started; version={VERSION}; TCP={HOST}:{PORT}; UDP={HOST}:{DISCOVERY_PORT}")


root = tk.Tk()
root.withdraw()

def update():
    global _last_overlay_reason

    # Separate UI heartbeat: detects a frozen Tkinter/main UI loop.
    write_watchdog_heartbeat("ui")

    status = _cached_shop_status

    with lock:
        current_remaining = max(0, int(remaining_seconds))
        zero = current_remaining <= 0

    if status == "TAMPERED":
        overlay_reason = "TIME_TAMPERED"
    elif status == "CLOSED_AFTER":
        overlay_reason = "SHOP_CLOSED"
    elif zero:
        overlay_reason = "NO_REMAINING_TIME"
    else:
        overlay_reason = "ACTIVE"

    if overlay_reason != _last_overlay_reason:
        write_log(
            f"Overlay state changed: {overlay_reason}; "
            f"shop_status={status}; remaining={current_remaining}s"
        )
        _last_overlay_reason = overlay_reason

    if status != "OPEN" or zero:
        # Overlay has no remaining-time display.
        update_remaining_time_display()
        show_overlay()
        # Hide the external timer while the overlay is active.
        if remaining_time_window is not None:
            try:
                remaining_time_window.withdraw()
            except tk.TclError:
                pass
    else:
        hide_overlay()
        if remaining_time_window is not None:
            try:
                remaining_time_window.deiconify()
            except tk.TclError:
                pass
        update_remaining_time_display()

    root.after(1000, update)

refresh_shop_status()
update()
root.mainloop()