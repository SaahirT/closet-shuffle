import colorsys
import json
import os
import re
import secrets
import sqlite3
from collections import Counter
from io import BytesIO
from itertools import combinations, product
from pathlib import Path
from random import randrange

from flask import (
    Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for,
)
from flask_wtf.csrf import CSRFProtect
from PIL import Image, ImageFilter, ImageOps, ImageStat
from werkzeug.security import check_password_hash, generate_password_hash

import outfit_ai
import weather as live_weather

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("CLOSET_SECRET_KEY")
if not app.config["SECRET_KEY"]:
    # Fall back to a throwaway key so the app still starts locally;
    # sessions will not survive a restart.
    app.logger.warning("CLOSET_SECRET_KEY is not set; using a temporary key.")
    app.config["SECRET_KEY"] = secrets.token_hex(32)
MAX_PHOTO_SIZE = 5 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024
CSRFProtect(app)

CATEGORIES = ("Top", "Bottom", "Shoes")
COLORS = (
    "Black", "White", "Gray", "Beige", "Navy", "Brown",
    "Blue", "Green", "Red", "Pink", "Purple", "Orange", "Yellow",
)
NEUTRALS = {"Black", "White", "Gray", "Beige", "Navy"}

instance_dir = Path(app.instance_path)
instance_dir.mkdir(exist_ok=True)
database_path = instance_dir / "closet.db"


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(database_path)
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS clothes (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN ('Top', 'Bottom', 'Shoes')),
            color TEXT
        );

        CREATE TABLE IF NOT EXISTS clothing_photos (
            item_id INTEGER PRIMARY KEY REFERENCES clothes(id) ON DELETE CASCADE,
            data BLOB NOT NULL
        );
    """)

    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {
            column["name"] for column in db.execute("PRAGMA table_info(clothes)")
        }
        if "color" not in columns:
            db.execute("ALTER TABLE clothes ADD COLUMN color TEXT")

        user_columns = {
            column["name"] for column in db.execute("PRAGMA table_info(users)")
        }
        for column, kind in (("location_name", "TEXT"), ("latitude", "REAL"), ("longitude", "REAL")):
            if column not in user_columns:
                db.execute(f"ALTER TABLE users ADD COLUMN {column} {kind}")


with app.app_context():
    init_db()


@app.before_request
def drop_stale_session():
    # A session can outlive its user (e.g. the database was reset). Clear it
    # so the app shows the sign-in page instead of failing on insert.
    user_id = session.get("user_id")
    if user_id is not None and get_db().execute(
        "SELECT 1 FROM users WHERE id = ?", (user_id,)
    ).fetchone() is None:
        session.clear()


def read_photo(upload):
    if upload is None or not upload.filename:
        return None

    data = upload.stream.read(MAX_PHOTO_SIZE + 1)
    if len(data) > MAX_PHOTO_SIZE:
        raise ValueError("Choose a photo up to 5 MB.")

    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 25_000_000:
                raise ValueError("Choose a photo up to 25 megapixels.")

            photo = ImageOps.exif_transpose(source)
            photo.thumbnail((720, 720))
            rgba = photo.convert("RGBA")
            background = Image.new("RGB", rgba.size, "white")
            background.paste(rgba, mask=rgba.getchannel("A"))

            output = BytesIO()
            background.save(output, format="JPEG", quality=85)
            return output.getvalue()
    except Image.DecompressionBombError as error:
        raise ValueError("Choose a photo up to 25 megapixels.") from error
    except (OSError, SyntaxError) as error:
        raise ValueError("Choose a readable JPG, PNG, or WebP image.") from error


DARK_BRIGHTNESS = 45   # average gray level out of 255
BLURRY_EDGE = 30       # strongest-edge level a sharp photo normally reaches
PLAIN_CONTRAST = 8     # below this the photo has too little detail to judge blur


def photo_quality_issues(jpeg_bytes):
    """Return friendly warnings when a photo is too dark or blurry to read."""
    with Image.open(BytesIO(jpeg_bytes)) as photo:
        gray = photo.convert("L")
    gray.thumbnail((512, 512))
    stats = ImageStat.Stat(gray)

    issues = []
    if stats.mean[0] < DARK_BRIGHTNESS:
        issues.append("This photo is too dark to see the clothes clearly. Try brighter lighting.")

    if stats.stddev[0] >= PLAIN_CONTRAST and min(gray.size) > 8:
        # Sharp photos have at least a few strong edges; blurry ones don't.
        # Crop the edge map because the filter marks the image border itself.
        edges = gray.filter(ImageFilter.FIND_EDGES)
        histogram = edges.crop((2, 2, edges.width - 2, edges.height - 2)).histogram()
        cutoff = sum(histogram) * 0.999
        running = 0
        for level, count in enumerate(histogram):
            running += count
            if running >= cutoff:
                break
        if level < BLURRY_EDGE:
            issues.append("This photo looks blurry. Hold the camera steady and retake it.")
    return issues


def name_pixel_color(r, g, b):
    """Map one pixel to the closest color in COLORS."""
    hue, saturation, value = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    hue *= 360
    if value < 0.22:
        return "Black"
    if saturation < 0.14:
        return "White" if value > 0.78 else "Gray"
    if 20 <= hue < 50 and saturation < 0.4 and value > 0.6:
        return "Beige"
    if 10 <= hue < 45 and value < 0.62:
        return "Brown"
    if 200 <= hue < 255 and value < 0.5:
        return "Navy"
    if (hue >= 330 or hue < 12) and saturation < 0.55 and value > 0.7:
        return "Pink"
    if hue < 12 or hue >= 345:
        return "Red"
    if hue < 42:
        return "Orange"
    if hue < 70:
        return "Yellow" if value > 0.6 else "Green"
    if hue < 170:
        return "Green"
    if hue < 255:
        return "Blue"
    if hue < 290:
        return "Purple"
    return "Pink"


def detect_photo_color(jpeg_bytes):
    """Guess the clothing color in a photo, or None if it isn't clear.

    The background is estimated from the photo's border, and only pixels near
    the middle that differ from it vote.
    """
    with Image.open(BytesIO(jpeg_bytes)) as photo:
        rgb = photo.convert("RGB")
    rgb.thumbnail((96, 96))
    width, height = rgb.size
    if min(width, height) < 10:
        return None
    pixels = rgb.load()

    border = [pixels[x, y] for x in range(width) for y in (0, height - 1)]
    border += [pixels[x, y] for y in range(height) for x in (0, width - 1)]
    background = tuple(sorted(c[i] for c in border)[len(border) // 2] for i in range(3))

    center = [
        pixels[x, y]
        for x in range(width // 5, width - width // 5)
        for y in range(height // 5, height - height // 5)
    ]
    foreground = [
        c for c in center if sum((c[i] - background[i]) ** 2 for i in range(3)) > 30 ** 2
    ] or center

    votes = Counter(name_pixel_color(*c) for c in foreground)
    color, count = votes.most_common(1)[0]
    # Shadows and seams make white clothes look partly gray.
    if color == "Gray" and votes["White"] >= 0.4 * len(foreground):
        color, count = "White", votes["White"]
    return color if count >= 0.4 * len(foreground) else None


def color_pair_score(first, second):
    if first is None or second is None:
        return 0
    if first == second or first in NEUTRALS or second in NEUTRALS:
        return 1
    return -1


def keyword_pattern(*words):
    return re.compile(r"\b(" + "|".join(re.escape(word) for word in words) + r")s?\b")


# The closet only stores a name, category and color, so weather matching reads
# garment words from the item name ("navy hoodie", "rain boots").
WARM_LAYERS = (
    "jacket", "coat", "hoodie", "sweater", "sweatshirt", "fleece", "puffer", "parka",
    "cardigan", "long sleeve", "thermal", "turtleneck", "flannel", "wool", "knit",
)
HEAVY_LAYERS = ("puffer", "parka", "coat", "thermal", "wool", "fleece", "turtleneck")
FULL_LENGTH = ("jeans", "pants", "trousers", "sweatpants", "joggers", "leggings", "chinos", "cargo")
LIGHT_PIECES = (
    "t-shirt", "t shirt", "tshirt", "tee", "tank", "shorts", "skirt", "sandal", "flip flop", "slide",
    "linen", "polo", "crop top", "short sleeve", "sundress",
)
OPEN_SHOES = ("sandal", "flip flop", "slide")

WEATHER_RULES = {
    "Sunny": {
        "good": keyword_pattern(*LIGHT_PIECES, "sneaker", "sunglasses"),
        "bad": keyword_pattern(*HEAVY_LAYERS),
    },
    "Hot": {
        "good": keyword_pattern(*LIGHT_PIECES),
        "bad": keyword_pattern(*WARM_LAYERS, "sweatpants", "boot"),
    },
    "Cloudy": {
        "good": keyword_pattern("cardigan", "hoodie", "long sleeve", "jeans", "sneaker"),
        "bad": keyword_pattern(),
    },
    "Windy": {
        "good": keyword_pattern("windbreaker", "jacket", "hoodie", *FULL_LENGTH),
        "bad": keyword_pattern("skirt", "dress", *OPEN_SHOES),
    },
    "Rainy": {
        "good": keyword_pattern("rain", "waterproof", "boot", "windbreaker", "poncho"),
        "bad": keyword_pattern("suede", "canvas", "linen", "shorts", *OPEN_SHOES),
    },
    "Snowy": {
        "good": keyword_pattern(*HEAVY_LAYERS, "boot", "beanie", "sweater", *FULL_LENGTH),
        "bad": keyword_pattern(
            "shorts", "skirt", "canvas", "mesh", "linen", "tank", "t-shirt", "tshirt", "tee",
            *OPEN_SHOES,
        ),
    },
    "Cold": {
        "good": keyword_pattern(*WARM_LAYERS, *FULL_LENGTH, "boot"),
        "bad": keyword_pattern(*LIGHT_PIECES),
    },
}
WEATHER_OPTIONS = tuple(WEATHER_RULES)

WEATHER_SWAPS = {
    "Sunny": {"Top": "a t-shirt or light top", "Bottom": "shorts or light pants", "Shoes": "sneakers or sandals"},
    "Hot": {"Top": "a t-shirt or tank top", "Bottom": "shorts or a skirt", "Shoes": "sandals or light sneakers"},
    "Cloudy": {"Top": "a light layer", "Bottom": "jeans", "Shoes": "sneakers"},
    "Windy": {"Top": "a jacket or hoodie", "Bottom": "full-length pants", "Shoes": "closed-toe shoes"},
    "Rainy": {"Top": "a rain jacket", "Bottom": "full-length pants", "Shoes": "boots or waterproof shoes"},
    "Snowy": {"Top": "a coat or warm sweater", "Bottom": "jeans or warm pants", "Shoes": "boots"},
    "Cold": {"Top": "a sweater, hoodie or jacket", "Bottom": "jeans or pants", "Shoes": "boots or closed sneakers"},
}


def weather_conditions(weather):
    """Accept one label ("Rainy"), several (("Rainy", "Cold")) or None."""
    if weather is None:
        return ()
    if isinstance(weather, str):
        weather = (weather,)
    return tuple(dict.fromkeys(label for label in weather if label in WEATHER_RULES))


def weather_text(weather):
    """'cold, rainy' style text for headings and tips."""
    return ", ".join(label.lower() for label in weather_conditions(weather))


def condition_fit(item, condition):
    rules = WEATHER_RULES[condition]
    name = item["name"].lower()
    return int(bool(rules["good"].search(name))) - int(bool(rules["bad"].search(name)))


def weather_fit(item, weather):
    """1 if the item suits the weather, -1 if it doesn't, 0 if unclear."""
    total = sum(condition_fit(item, condition) for condition in weather_conditions(weather))
    return max(-1, min(1, total))


def outfit_rating(outfit, weather=None):
    """Score an outfit from 50 (poor) to 100 (great) on color and weather."""
    colors = [item["color"] for item in outfit]
    pairs = list(combinations(colors, 2))
    color_part = (
        (sum(color_pair_score(a, b) for a, b in pairs) + len(pairs)) / (2 * len(pairs))
        if pairs else 0.5
    )
    if not weather_conditions(weather):
        return round(50 + 50 * color_part)

    weather_part = (sum(weather_fit(item, weather) for item in outfit) + len(outfit)) / (2 * len(outfit))
    return round(50 + 50 * (0.6 * color_part + 0.4 * weather_part))


def rating_label(rating):
    if rating >= 90:
        return "Great fit"
    if rating >= 80:
        return "Good fit"
    if rating >= 70:
        return "Okay fit"
    return "Needs work"


def outfit_tips(outfit, weather=None):
    """Concrete changes that would raise the outfit's rating."""
    tips = []
    for first, second in combinations(outfit, 2):
        if color_pair_score(first["color"], second["color"]) < 0:
            tips.append(
                f"The {first['color'].lower()} {first['category'].lower()} and "
                f"{second['color'].lower()} {second['category'].lower()} compete. Swap one for a "
                "neutral (black, white, gray, beige or navy)."
            )

    for item in outfit:
        if weather_fit(item, weather) < 0:
            worst = min(weather_conditions(weather), key=lambda condition: condition_fit(item, condition))
            tips.append(
                f"{item['name']} isn't great for {weather_text(weather)} weather. "
                f"Try {WEATHER_SWAPS[worst][item['category']]}."
            )

    untagged = [item["name"] for item in outfit if item["color"] is None]
    if untagged:
        tips.append(f"Add a color to {', '.join(untagged)} for a more accurate score.")
    return tips


LIVE = "live"


def clean_weather_choice(choice):
    """A weather form value: "live", one of WEATHER_OPTIONS, or "" for any weather."""
    return choice if choice == LIVE or choice in WEATHER_RULES else ""


def user_location():
    row = get_db().execute(
        "SELECT location_name, latitude, longitude FROM users WHERE id = ?",
        (session.get("user_id"),),
    ).fetchone()
    if row is None or row["latitude"] is None:
        return None
    return dict(row)


def live_report(location):
    """(weather data, error message) for a saved location."""
    if location is None:
        return None, None
    try:
        return live_weather.get_weather(location["latitude"], location["longitude"]), None
    except live_weather.WeatherError as error:
        return None, str(error)


def conditions_for(choice):
    """Turn a weather form value into the labels the scoring uses."""
    if choice == LIVE:
        report, _error = live_report(user_location())
        return live_weather.conditions(report) if report else ()
    return weather_conditions(choice)


def pick_outfit(items_by_category, previous_ids, weather=None):
    best_outfit = ()
    previous_outfit = ()
    best_score = -1
    ties = 0

    for outfit in product(*items_by_category.values()):
        outfit_ids = tuple(item["id"] for item in outfit)
        if outfit_ids == previous_ids:
            previous_outfit = outfit
            continue

        score = outfit_rating(outfit, weather)

        if score > best_score:
            best_outfit, best_score, ties = outfit, score, 1
        elif score == best_score:
            ties += 1
            if randrange(ties) == 0:
                best_outfit = outfit

    return best_outfit or previous_outfit


def explain_outfit(outfit):
    colors = [item["color"] for item in outfit if item["color"] is not None]
    if len(colors) < 2:
        return (
            "There are too few tagged pieces in this outfit to compare colors. "
            "Tag at least two items in different categories to get color matches."
        )

    matches = []
    accent_pairs = []

    for first, second in combinations(colors, 2):
        if first == second:
            matches.append(f"{first} repeats across pieces")
        elif color_pair_score(first, second) > 0:
            matches.append(f"{first} and {second} work together because at least one is a neutral")
        else:
            accent_pairs.append(f"{first.lower()} and {second.lower()}")

    reasons = [f"{match}." for match in dict.fromkeys(matches)]
    if accent_pairs:
        pairs = ", ".join(dict.fromkeys(accent_pairs))
        reasons.append(f"Different accent colors lower the match score: {pairs}.")
    if len(colors) < len(outfit):
        reasons.append("One item has an unknown color, so only the tagged pieces were compared.")

    return " ".join(reasons)


@app.get("/")
def home():
    response = Response(render_closet())
    if request.args.get("shuffle") == "1":
        response.cache_control.no_store = True
    return response


def render_closet(error=None, draft_name="", draft_category="", draft_color=None, rating_result=None):
    user_id = session.get("user_id")
    clothes = []
    outfit = ()
    outfit_reason = ""
    outfit_score = None
    tips = []
    missing_categories = []
    location = live = live_error = None
    weather_choice = ""
    weather = ()

    if user_id is not None:
        clothes = get_db().execute(
            """
            SELECT id, name, category, color, EXISTS (
                SELECT 1 FROM clothing_photos WHERE item_id = clothes.id
            ) AS has_photo
            FROM clothes WHERE user_id = ? ORDER BY id
            """,
            (user_id,),
        ).fetchall()

        location = user_location()
        live, live_error = live_report(location)
        shuffling = request.method == "GET" and request.args.get("shuffle") == "1"
        if shuffling:
            weather_choice = clean_weather_choice(request.args.get("weather", ""))
        elif location is not None:
            weather_choice = LIVE
        if weather_choice == LIVE:
            weather = live_weather.conditions(live) if live else ()
        else:
            weather = weather_conditions(weather_choice)

        if shuffling:
            items_by_category = {category: [] for category in CATEGORIES}

            for item in clothes:
                items_by_category[item["category"]].append(item)

            missing_categories = [
                category for category, items in items_by_category.items() if not items
            ]

            if not missing_categories:
                previous_ids = tuple(session.get("last_outfit_ids", ()))
                outfit = pick_outfit(items_by_category, previous_ids, weather)
                outfit_ids = tuple(item["id"] for item in outfit)
                session["last_outfit_ids"] = list(outfit_ids)

                outfit_score = outfit_rating(outfit, weather)
                tips = outfit_tips(outfit, weather)
                outfit_reason = explain_outfit(outfit)
                if outfit_ids == previous_ids:
                    outfit_reason = (
                        "This is the only complete outfit in your closet. "
                        + outfit_reason
                    )

    return render_template(
        "index.html",
        clothes=clothes,
        outfit=outfit,
        outfit_reason=outfit_reason,
        outfit_score=outfit_score,
        outfit_label=rating_label(outfit_score) if outfit_score is not None else "",
        tips=tips,
        missing_categories=missing_categories,
        colors=COLORS,
        weather_options=WEATHER_OPTIONS,
        photo_rating_enabled=outfit_ai.is_configured(),
        weather_choice=weather_choice,
        weather_label=weather_text(weather),
        location=location,
        live_summary=live_weather.summary(live) if live else "",
        live_conditions=live_weather.conditions(live) if live else (),
        live_advice=live_weather.advice(live) if live else [],
        live_error=live_error,
        rating_result=rating_result,
        error=error,
        draft_name=draft_name,
        draft_category=draft_category,
        draft_color=draft_color,
    )


@app.post("/clothes")
def add_clothing():
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    category = request.form.get("category", "")
    color = request.form.get("color") or None

    if not 1 <= len(name) <= 80 or category not in CATEGORIES:
        return render_closet(
            "Enter an item name of 1–80 characters and choose a category.",
            name[:80],
            category,
            color,
        ), 400

    if color is not None and color not in COLORS:
        return render_closet("Choose a color from the list.", name, category), 400

    try:
        photo = read_photo(request.files.get("photo"))
    except ValueError as error:
        return render_closet(str(error), name, category, color), 400

    if photo is not None and color is None:
        color = detect_photo_color(photo)
        if color is not None:
            flash(f"We read the color of {name} from the photo as {color}. Use Edit if that's wrong.")

    db = get_db()
    with db:
        item = db.execute(
            "INSERT INTO clothes (user_id, name, category, color) VALUES (?, ?, ?, ?)",
            (user_id, name, category, color),
        )
        if photo is not None:
            db.execute(
                "INSERT INTO clothing_photos (item_id, data) VALUES (?, ?)",
                (item.lastrowid, photo),
            )

    if photo is not None:
        for issue in photo_quality_issues(photo):
            flash(f"{name} was saved, but: {issue}")
    return redirect(url_for("home"))


def clean_pieces(raw_pieces):
    """Keep at most one valid piece per category, in Top/Bottom/Shoes order."""
    by_category = {}
    for piece in raw_pieces if isinstance(raw_pieces, list) else []:
        if not isinstance(piece, dict):
            continue
        category = piece.get("category")
        name = str(piece.get("name", "")).strip()[:80]
        color = piece.get("color")
        if category in CATEGORIES and name and category not in by_category:
            by_category[category] = {
                "category": category,
                "name": name,
                "color": color if color in COLORS else None,
            }
    return [by_category[category] for category in CATEGORIES if category in by_category]


def best_closet_match(pieces, category, weather):
    """The closet item in `category` that gives the photographed outfit the top score."""
    candidates = get_db().execute(
        "SELECT id, name, category, color FROM clothes WHERE user_id = ? AND category = ?",
        (session["user_id"], category),
    ).fetchall()
    if not candidates:
        return None
    best = max(candidates, key=lambda item: outfit_rating([*pieces, item], weather))
    return best, outfit_rating([*pieces, best], weather)


def rate_pieces(pieces, weather_choice, confirmed, picked_ids=None):
    """Score pieces from the closet picker (picked_ids given) or from a photo."""
    present = {piece["category"] for piece in pieces}
    if not confirmed and not {"Top", "Bottom"} <= present:
        shown = " and ".join(f"your {piece['category'].lower()} ({piece['name']})" for piece in pieces)
        if picked_ids is not None:
            message = (
                f"Hey, you only picked {shown}, not a full outfit. "
                "Want to go ahead and rate just that, or pick the rest of the outfit?"
            )
            confirm_action = url_for("rate_closet_outfit")
            confirm_fields = {f"{category.lower()}_id": item_id for category, item_id in picked_ids.items()}
            confirm_fields["confirmed"] = "1"
        else:
            message = (
                f"Hey, this picture only shows {shown}, not your full outfit. "
                "Want to go ahead and rate just that, or retake the photo with your whole outfit?"
            )
            confirm_action = url_for("confirm_rating")
            confirm_fields = {"pieces": json.dumps(pieces)}
        confirm_fields["weather"] = weather_choice
        return render_closet(rating_result={
            "partial": True,
            "message": message,
            "confirm_action": confirm_action,
            "confirm_fields": confirm_fields,
            "picked_ids": picked_ids or {},
            "weather": weather_choice,
        })

    weather = conditions_for(weather_choice)
    rating = outfit_rating(pieces, weather)
    tips = outfit_tips(pieces, weather)
    for category in CATEGORIES:
        if category in present:
            continue
        match = best_closet_match(pieces, category, weather)
        if match is None:
            piece = "shoes" if category == "Shoes" else f"a {category.lower()}"
            tips.append(f"Add {piece} to your closet so we can complete this look.")
        else:
            item, new_rating = match
            missing = "in the photo" if picked_ids is None else "picked"
            tips.append(
                f"No {category.lower()} {missing}. Your {item['name']} would complete it"
                f" and score {new_rating}."
            )

    return render_closet(rating_result={
        "partial": False,
        "from_photo": picked_ids is None,
        "picked_ids": picked_ids or {},
        "pieces": pieces,
        "weather": weather_choice,
        "weather_text": weather_text(weather),
        "score": rating,
        "label": rating_label(rating),
        "tips": tips,
    })


@app.post("/rate/closet")
def rate_closet_outfit():
    """Rate an outfit picked from the user's own closet. No photo or API key needed."""
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    weather = clean_weather_choice(request.form.get("weather", ""))

    pieces = []
    picked_ids = {}
    db = get_db()
    for category in CATEGORIES:
        raw_id = request.form.get(f"{category.lower()}_id", "")
        if not raw_id.isdigit():
            continue
        item = db.execute(
            "SELECT id, name, category, color FROM clothes WHERE id = ? AND user_id = ? AND category = ?",
            (int(raw_id), user_id, category),
        ).fetchone()
        if item is not None:
            pieces.append(item)
            picked_ids[category] = item["id"]

    if not pieces:
        return render_closet("Pick at least one item from your closet to rate."), 400

    return rate_pieces(pieces, weather, bool(request.form.get("confirmed")), picked_ids)


@app.post("/rate")
def rate_outfit():
    if session.get("user_id") is None:
        return redirect(url_for("home"))

    weather = clean_weather_choice(request.form.get("weather", ""))

    try:
        photo = read_photo(request.files.get("photo"))
    except ValueError as error:
        return render_closet(str(error)), 400
    if photo is None:
        return render_closet("Choose a photo of your outfit to rate."), 400

    issues = photo_quality_issues(photo)
    if issues and not request.form.get("ignore_quality"):
        return render_closet(rating_result={"quality_issues": issues}), 422

    try:
        analysis = outfit_ai.analyze_outfit_photo(photo, COLORS)
    except outfit_ai.PhotoAnalysisUnavailable:
        return render_closet(
            "Outfit photo rating needs a Claude API key. Set ANTHROPIC_API_KEY and restart the app."
        ), 503
    except outfit_ai.PhotoAnalysisError as error:
        return render_closet(str(error)), 502

    pieces = clean_pieces(analysis.get("pieces"))
    if not analysis.get("shows_clothing") or not pieces:
        problem = analysis.get("problem") or "Try a clearer photo of what you're wearing."
        return render_closet(f"We couldn't find any clothing in that photo. {problem}"), 422

    return rate_pieces(pieces, weather, confirmed=False)


@app.post("/rate/confirm")
def confirm_rating():
    if session.get("user_id") is None:
        return redirect(url_for("home"))

    weather = clean_weather_choice(request.form.get("weather", ""))
    try:
        pieces = clean_pieces(json.loads(request.form.get("pieces", "")))
    except json.JSONDecodeError:
        pieces = []
    if not pieces:
        return render_closet("Upload the photo again to rate it."), 400

    return rate_pieces(pieces, weather, confirmed=True)


@app.post("/location")
def set_location():
    """Save where the user is, from a city name or the browser's location."""
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    raw_lat = request.form.get("latitude", "")
    raw_lon = request.form.get("longitude", "")
    if raw_lat and raw_lon:
        try:
            latitude, longitude = float(raw_lat), float(raw_lon)
        except ValueError:
            latitude = longitude = None
        if latitude is None or not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            return render_closet("That location doesn't look right. Try typing your city instead."), 400
        name = "your current location"
    else:
        city = request.form.get("city", "").strip()[:100]
        if not city:
            return render_closet("Type a city, or use your current location."), 400
        try:
            place = live_weather.find_city(city)
        except live_weather.WeatherError as error:
            return render_closet(str(error)), 502
        if place is None:
            return render_closet(f"Couldn't find a city called {city}. Check the spelling."), 404
        name, latitude, longitude = place["name"], place["latitude"], place["longitude"]

    db = get_db()
    with db:
        db.execute(
            "UPDATE users SET location_name = ?, latitude = ?, longitude = ? WHERE id = ?",
            (name, latitude, longitude, user_id),
        )
    flash(f"Live weather is now set to {name}.")
    return redirect(url_for("home"))


@app.errorhandler(413)
def upload_too_large(_error):
    return render_closet("Choose a photo up to 5 MB."), 413


@app.get("/clothes/<int:item_id>/photo")
def clothing_photo(item_id):
    photo = get_db().execute(
        """
        SELECT clothing_photos.data
        FROM clothing_photos JOIN clothes ON clothes.id = clothing_photos.item_id
        WHERE clothes.id = ? AND clothes.user_id = ?
        """,
        (item_id, session.get("user_id")),
    ).fetchone()
    if photo is None:
        abort(404)

    return Response(
        photo["data"],
        mimetype="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.post("/clothes/<int:item_id>/edit")
def edit_clothing(item_id):
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    category = request.form.get("category", "")
    submitted_color = request.form.get("color")
    color = submitted_color or None

    if not 1 <= len(name) <= 80 or category not in CATEGORIES:
        return render_closet("Enter an item name of 1–80 characters and choose a category."), 400

    if color is not None and color not in COLORS:
        return render_closet("Choose a color from the list."), 400

    try:
        photo = read_photo(request.files.get("photo"))
    except ValueError as error:
        return render_closet(str(error)), 400
    remove_photo = photo is None and bool(request.form.get("remove_photo"))

    if photo is not None and submitted_color == "":
        color = detect_photo_color(photo)
        if color is not None:
            flash(f"We read the color of {name} from the new photo as {color}.")

    db = get_db()
    with db:
        result = db.execute(
            """
            UPDATE clothes
            SET name = ?, category = ?,
                color = CASE WHEN ? THEN ? ELSE color END
            WHERE id = ? AND user_id = ?
            """,
            (name, category, submitted_color is not None, color, item_id, user_id),
        )
        if result.rowcount == 0:
            abort(404)
        if photo is not None:
            db.execute(
                "INSERT OR REPLACE INTO clothing_photos (item_id, data) VALUES (?, ?)",
                (item_id, photo),
            )
        elif remove_photo:
            db.execute("DELETE FROM clothing_photos WHERE item_id = ?", (item_id,))

    if photo is not None:
        for issue in photo_quality_issues(photo):
            flash(f"{name} was updated, but: {issue}")
    return redirect(url_for("home"))


@app.post("/clothes/<int:item_id>/delete")
def delete_clothing(item_id):
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    db = get_db()
    with db:
        result = db.execute(
            "DELETE FROM clothes WHERE id = ? AND user_id = ?",
            (item_id, user_id),
        )
        if result.rowcount == 0:
            abort(404)

    if item_id in session.get("last_outfit_ids", ()):
        session.pop("last_outfit_ids", None)

    return redirect(url_for("home"))


@app.post("/register")
def register():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    if not 3 <= len(username) <= 30 or not 8 <= len(password) <= 128:
        return render_closet(
            "Use 3–30 characters for your username and 8–128 for your password."
        ), 400

    db = get_db()
    try:
        with db:
            user = db.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                (username, generate_password_hash(password)),
            )
    except sqlite3.IntegrityError:
        return render_closet("That username is taken."), 409

    session.clear()
    session["user_id"] = user.lastrowid
    session["username"] = username
    return redirect(url_for("home"))


@app.post("/login")
def login():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    user = get_db().execute(
        "SELECT id, username, password_hash FROM users WHERE username = ?",
        (username,),
    ).fetchone()

    if user is None or len(password) > 128 or not check_password_hash(
        user["password_hash"], password
    ):
        return render_closet("Incorrect username or password."), 401

    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    return redirect(url_for("home"))


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))