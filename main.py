import glob
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from flask import Flask, jsonify, render_template, request

app = Flask(__name__)

EDGE_TTS = "/home/theo/piper-env/bin/edge-tts"
VOICE = "en-GB-SoniaNeural"

SILAS_HOST = "localhost"
SILAS_PORT = 11434      
SILAS_COMMANDS = {
    "start": ["sudo", "-n", "systemctl", "start", "silas"],
    "stop": ["sudo", "-n", "systemctl", "stop", "silas"],
    "restart": ["sudo", "-n", "systemctl", "restart", "silas"],
}

LAT, LON = 55.615, -4.67
NEWS_FEED = "https://feeds.bbci.co.uk/news/rss.xml"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "SageNav"})
    with urllib.request.urlopen(req, timeout=8) as response:
        return response.read()


@app.route("/")
def index():
    return render_template("index.html")


CODES = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy",
         45: "Fog", 48: "Freezing fog", 51: "Light drizzle", 53: "Drizzle",
         55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
         61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
         67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
         77: "Snow grains", 80: "Light showers", 81: "Showers",
         82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers",
         95: "Thunderstorm", 96: "Thunder and hail", 99: "Thunder and hail"}


@app.route("/weather")
def weather():
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={LAT}&longitude={LON}"
           "&current=temperature_2m,apparent_temperature,relative_humidity_2m,"
           "wind_speed_10m,weather_code"
           "&hourly=temperature_2m,precipitation_probability,weather_code"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
           "precipitation_probability_max,sunrise,sunset"
           "&forecast_hours=24&wind_speed_unit=mph&timezone=auto")
    try:
        data = json.loads(fetch(url))
        now, h, d = data["current"], data["hourly"], data["daily"]
        temp = round(now["temperature_2m"])
        hours = [dict(time=t[11:], temp=round(h["temperature_2m"][i]),
                      rain=h["precipitation_probability"][i] or 0,
                      sky=CODES.get(h["weather_code"][i], ""))
                 for i, t in enumerate(h["time"])]
        days = [dict(date=t, high=round(d["temperature_2m_max"][i]),
                     low=round(d["temperature_2m_min"][i]),
                     rain=d["precipitation_probability_max"][i] or 0,
                     sky=CODES.get(d["weather_code"][i], ""))
                for i, t in enumerate(d["time"])]
        return jsonify(
            display=f"{temp}°C", speech=f"It is {temp} degrees currently",
            sky=CODES.get(now["weather_code"], ""),
            feels=round(now["apparent_temperature"]),
            humidity=now["relative_humidity_2m"],
            wind=round(now["wind_speed_10m"]),
            sunrise=d["sunrise"][0][11:], sunset=d["sunset"][0][11:],
            hours=hours, days=days)
    except Exception:
        app.logger.exception("Weather failed")
        return jsonify(display="Weather unavailable",
                       speech="Weather unavailable"), 502


@app.route("/news")
def news():
    try:
        root = ET.fromstring(fetch(NEWS_FEED))
        stories = [dict(title=i.findtext("title"),
                        summary=i.findtext("description") or "No summary available.",
                        link=i.findtext("link"))
                   for i in root.findall("./channel/item")[:5]]
        return jsonify(headlines=stories,
                       speech="Here are the latest headlines")
    except Exception:
        app.logger.exception("News failed")
        return jsonify(display="News unavailable",
                       speech="News unavailable"), 502


class Article(HTMLParser):
    SKIP = {"figure", "nav", "aside", "footer"}

    def __init__(self):
        super().__init__()
        self.inside = self.skipped = 0
        self.in_p = False
        self.paragraphs = []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.inside += 1
        elif tag in self.SKIP:
            self.skipped += 1
        elif tag == "p" and self.inside and not self.skipped:
            self.in_p = True
            self.paragraphs.append("")

    def handle_endtag(self, tag):
        if tag == "article":
            self.inside -= 1
        elif tag in self.SKIP:
            self.skipped -= 1
        elif tag == "p":
            self.in_p = False

    def handle_data(self, data):
        if self.in_p:
            self.paragraphs[-1] += data


@app.route("/story")
def story():
    url = request.args.get("url", "")
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ("www.bbc.co.uk", "www.bbc.com"):
        return jsonify(paragraphs=[]), 400
    try:
        parser = Article()
        parser.feed(fetch(url).decode("utf-8", errors="replace"))
        return jsonify(paragraphs=[p.strip() for p in parser.paragraphs if p.strip()])
    except Exception:
        app.logger.exception("Story failed")
        return jsonify(paragraphs=[]), 502


def silas_ip():
    try:
        if SILAS_HOST not in ("localhost", "127.0.0.1"):
            return socket.gethostbyname(SILAS_HOST)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "Unknown"


@app.route("/silas")
def silas():
    try:
        with socket.create_connection((SILAS_HOST, SILAS_PORT), timeout=3):
            pass
        return jsonify(display="Online", speech="Silas is running smoothly", ip=silas_ip())
    except OSError:
        return jsonify(display="Offline", speech="Silas seems to be offline", ip=silas_ip())


@app.route("/silas/<action>", methods=["POST"])
def silas_control(action):
    if action not in SILAS_COMMANDS or request.headers.get("X-Sage") != "1":
        return jsonify(display="Not allowed", speech="Not allowed"), 403
    try:
        subprocess.run(SILAS_COMMANDS[action], check=True, timeout=30)
        message = f"Silas {action} command sent"
    except (OSError, subprocess.SubprocessError):
        app.logger.exception("Silas %s failed", action)
        message = f"Silas {action} failed"
    return jsonify(display=message, speech=message)


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def cpu_times():
    values = [int(v) for v in read("/proc/stat").splitlines()[0].split()[1:9]]
    return sum(values), values[3] + values[4] 


def sensors():
    temps, fans = [], []
    for chip in glob.glob("/sys/class/hwmon/hwmon*"):
        name = read(chip + "/name")
        for path in sorted(glob.glob(chip + "/temp*_input")):
            label = read(path.replace("_input", "_label"))
            if read(path).lstrip("-").isdigit():
                temps.append((f"{name} {label}".strip(), int(read(path)) / 1000))
        for path in sorted(glob.glob(chip + "/fan*_input")):
            if read(path).isdigit():
                fans.append(int(read(path)))
    if not temps:  
        for zone in glob.glob("/sys/class/thermal/thermal_zone*"):
            if read(zone + "/temp").isdigit():
                temps.append((read(zone + "/type"), int(read(zone + "/temp")) / 1000))
    return temps, fans


@app.route("/system")
def system():
    try:
        total1, idle1 = cpu_times()
        time.sleep(0.5)
        total2, idle2 = cpu_times()
        usage = round(100 * (1 - (idle2 - idle1) / max(total2 - total1, 1)))

        temps, fans = sensors()
        cpu = [t for n, t in temps if any(k in n.lower() for k in ("cpu", "coretemp", "k10temp", "x86_pkg", "package"))]
        cpu_temp = round(max(cpu)) if cpu else None

        memory = {line.split(":")[0]: int(line.split()[1]) for line in read("/proc/meminfo").splitlines()}
        used = (memory["MemTotal"] - memory["MemAvailable"]) / 1048576
        disk = shutil.disk_usage("/")
        minutes = int(float(read("/proc/uptime").split()[0]) // 60)

        stats = [
            ("CPU temperature", f"{cpu_temp}°C" if cpu_temp is not None else "No sensor"),
            ("CPU usage", f"{usage}%"),
            ("CPU cores", str(os.cpu_count())),
            ("Load average", " ".join(f"{x:.2f}" for x in os.getloadavg())),
            ("Memory", f"{used:.1f} of {memory['MemTotal'] / 1048576:.1f} GB"),
            ("Disk", f"{disk.used / 1e9:.0f} of {disk.total / 1e9:.0f} GB"),
            ("Uptime", f"{minutes // 1440}d {minutes % 1440 // 60}h {minutes % 60}m"),
        ]
        stats += [(f"Temp: {n}", f"{t:.0f}°C") for n, t in temps]
        stats += [(f"Fan {i}", f"{rpm} rpm") for i, rpm in enumerate(fans, 1)]
        speech = f"CPU is at {usage} percent"
        if cpu_temp is not None:
            speech += f" and {cpu_temp} degrees"
        return jsonify(stats=stats, speech=speech)
    except Exception:
        app.logger.exception("System stats failed")
        return jsonify(stats=[], speech="System stats unavailable"), 502


@app.route("/sonia")
def sonia():
    text = request.args.get("text", "").strip()[:3000]
    if not text:
        return "", 204
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = folder + "/speech.mp3"
            subprocess.run([EDGE_TTS, "--voice", VOICE, "--text=" + text,
                            "--write-media", path], check=True, timeout=60)
            with open(path, "rb") as f:
                return app.response_class(f.read(), mimetype="audio/mpeg")
    except (OSError, subprocess.SubprocessError):
        app.logger.exception("Sonia failed")
        return "", 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
