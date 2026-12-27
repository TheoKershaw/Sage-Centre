import json
import socket
import subprocess
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from flask import Flask, jsonify, render_template, request

app = Flask(__name__)

EDGE_TTS = "/home/theo/piper-env/bin/edge-tts"
VOICE = "en-GB-SoniaNeural"

SILAS_HOST = "localhost"  # or Silas's IP, e.g. "192.168.1.50"
SILAS_PORT = 11434        # change to the port Silas uses
# Change these if Silas isn't a Linux service called "silas"
SILAS_COMMANDS = {
    "start": ["sudo", "-n", "systemctl", "start", "silas"],
    "stop": ["sudo", "-n", "systemctl", "stop", "silas"],
    "restart": ["sudo", "-n", "systemctl", "restart", "silas"],
}

# Change these to your location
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
    """Collects the text of the paragraphs inside a page's <article>."""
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
    # Only fetch BBC pages
    if parts.scheme != "https" or parts.hostname not in ("www.bbc.co.uk", "www.bbc.com"):
        return jsonify(paragraphs=[]), 400
    try:
        parser = Article()
        parser.feed(fetch(url).decode("utf-8", errors="replace"))
        return jsonify(paragraphs=[p.strip() for p in parser.paragraphs if p.strip()])
    except Exception:
        app.logger.exception("Story failed")
        return jsonify(paragraphs=[]), 502


@app.route("/silas")
def silas():
    try:
        with socket.create_connection((SILAS_HOST, SILAS_PORT), timeout=3):
            pass
        return jsonify(display="Online", speech="Silas is running smoothly")
    except OSError:
        return jsonify(display="Offline", speech="Silas seems to be offline")


@app.route("/silas/<action>", methods=["POST"])
def silas_control(action):
    # The header stops other websites from triggering these
    if action not in SILAS_COMMANDS or request.headers.get("X-Sage") != "1":
        return jsonify(display="Not allowed", speech="Not allowed"), 403
    try:
        subprocess.run(SILAS_COMMANDS[action], check=True, timeout=30)
        message = f"Silas {action} command sent"
    except (OSError, subprocess.SubprocessError):
        app.logger.exception("Silas %s failed", action)
        message = f"Silas {action} failed"
    return jsonify(display=message, speech=message)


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
