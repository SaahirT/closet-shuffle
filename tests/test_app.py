import os
import re
from io import BytesIO

import pytest
from PIL import Image

os.environ.setdefault("CLOSET_SECRET_KEY", "test-secret")

import app as closet  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(closet, "database_path", tmp_path / "test.db")
    closet.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with closet.app.app_context():
        closet.init_db()
    with closet.app.test_client() as c:
        yield c


def register(client, username="alice", password="password123"):
    return client.post("/register", data={"username": username, "password": password})


def login(client, username="alice", password="password123"):
    return client.post("/login", data={"username": username, "password": password})


def add(client, name, category, color="", photo=None):
    data = {"name": name, "category": category, "color": color}
    if photo is not None:
        data["photo"] = photo
    return client.post("/clothes", data=data, content_type="multipart/form-data")


def image_file(fmt="PNG", size=(50, 50), name="shirt.png", mode="RGB"):
    buf = BytesIO()
    Image.new(mode, size, "red").save(buf, format=fmt)
    buf.seek(0)
    return (buf, name)


def items(client):
    with closet.app.app_context():
        return [dict(r) for r in closet.get_db().execute("SELECT * FROM clothes ORDER BY id")]


def outfit_ids(html):
    section = html.split("Your Outfit", 1)[1].split("Why this outfit", 1)[0]
    return re.findall(r"(Top|Bottom|Shoes): ([^\n<]+)", section)


# ---------- auth ----------

def test_home_logged_out(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"Sign in or create an account" in r.data


def test_register_and_login(client):
    assert register(client).status_code == 302
    assert b"Welcome, alice!" in client.get("/").data
    client.post("/logout")
    assert b"Sign in" in client.get("/").data
    assert login(client).status_code == 302
    assert b"Welcome, alice!" in client.get("/").data


def test_register_validation(client):
    assert register(client, "ab").status_code == 400
    assert register(client, password="short").status_code == 400
    assert register(client, "x" * 31).status_code == 400


def test_duplicate_username_case_insensitive(client):
    register(client, "Alice")
    client.post("/logout")
    r = register(client, "alice")
    assert r.status_code == 409
    assert b"That username is taken" in r.data


def test_login_case_insensitive(client):
    register(client, "Alice")
    client.post("/logout")
    assert login(client, "ALICE").status_code == 302


def test_bad_login(client):
    register(client)
    client.post("/logout")
    assert login(client, password="wrongpass1").status_code == 401
    assert login(client, "nobody").status_code == 401
    assert login(client, password="x" * 200).status_code == 401


def test_csrf_enforced(client):
    closet.app.config["WTF_CSRF_ENABLED"] = True
    try:
        assert register(client).status_code == 400
    finally:
        closet.app.config["WTF_CSRF_ENABLED"] = False


# ---------- clothes CRUD ----------

def test_add_requires_login(client):
    assert add(client, "Shirt", "Top").status_code == 302
    assert items(client) == []


def test_add_item(client):
    register(client)
    assert add(client, "White Tee", "Top", "White").status_code == 302
    assert items(client)[0]["name"] == "White Tee"
    assert b"White Tee" in client.get("/").data


def test_add_item_validation(client):
    register(client)
    assert add(client, "", "Top").status_code == 400
    assert add(client, "x" * 81, "Top").status_code == 400
    assert add(client, "Hat", "Hat").status_code == 400
    assert add(client, "Shirt", "Top", "Chartreuse").status_code == 400
    assert items(client) == []


def test_add_error_keeps_draft(client):
    register(client)
    r = add(client, "", "Bottom", "Blue")
    assert b'value="Bottom"\n' in r.data or b"Bottom" in r.data
    assert re.search(rb'<option value="Blue"\s*selected', r.data)


def test_edit_item(client):
    register(client)
    add(client, "Tee", "Top", "Red")
    item_id = items(client)[0]["id"]
    r = client.post(f"/clothes/{item_id}/edit", data={"name": "Jeans", "category": "Bottom", "color": "Blue"})
    assert r.status_code == 302
    assert items(client)[0] | {} == {**items(client)[0], "name": "Jeans", "category": "Bottom", "color": "Blue"}


def test_edit_without_color_field_keeps_color(client):
    register(client)
    add(client, "Tee", "Top", "Red")
    item_id = items(client)[0]["id"]
    client.post(f"/clothes/{item_id}/edit", data={"name": "Tee2", "category": "Top"})
    assert items(client)[0]["color"] == "Red"


def test_edit_to_unknown_color(client):
    register(client)
    add(client, "Tee", "Top", "Red")
    item_id = items(client)[0]["id"]
    client.post(f"/clothes/{item_id}/edit", data={"name": "Tee", "category": "Top", "color": ""})
    assert items(client)[0]["color"] is None


def test_edit_validation(client):
    register(client)
    add(client, "Tee", "Top")
    item_id = items(client)[0]["id"]
    assert client.post(f"/clothes/{item_id}/edit", data={"name": "", "category": "Top"}).status_code == 400
    assert client.post(f"/clothes/{item_id}/edit", data={"name": "a", "category": "Top", "color": "Nope"}).status_code == 400


def test_delete_item(client):
    register(client)
    add(client, "Tee", "Top")
    item_id = items(client)[0]["id"]
    assert client.post(f"/clothes/{item_id}/delete").status_code == 302
    assert items(client) == []
    assert client.post(f"/clothes/{item_id}/delete").status_code == 404


def test_users_cannot_touch_each_others_items(client):
    register(client, "alice")
    add(client, "Alice Tee", "Top", photo=image_file())
    item_id = items(client)[0]["id"]
    client.post("/logout")
    register(client, "bob")
    assert b"Alice Tee" not in client.get("/").data
    assert client.post(f"/clothes/{item_id}/edit", data={"name": "x", "category": "Top"}).status_code == 404
    assert client.post(f"/clothes/{item_id}/delete").status_code == 404
    assert client.get(f"/clothes/{item_id}/photo").status_code == 404
    client.post("/logout")
    assert client.get(f"/clothes/{item_id}/photo").status_code == 404


# ---------- photos ----------

@pytest.mark.parametrize("fmt,name,mode", [("PNG", "a.png", "RGBA"), ("JPEG", "a.jpg", "RGB"), ("WEBP", "a.webp", "RGB")])
def test_photo_upload_formats(client, fmt, name, mode):
    register(client)
    assert add(client, "Tee", "Top", photo=image_file(fmt, name=name, mode=mode)).status_code == 302
    item_id = items(client)[0]["id"]
    r = client.get(f"/clothes/{item_id}/photo")
    assert r.status_code == 200 and r.mimetype == "image/jpeg"
    assert Image.open(BytesIO(r.data)).format == "JPEG"


def test_photo_resized(client):
    register(client)
    add(client, "Tee", "Top", photo=image_file(size=(2000, 1000)))
    r = client.get(f"/clothes/{items(client)[0]['id']}/photo")
    assert max(Image.open(BytesIO(r.data)).size) == 720


def test_photo_rejects_non_image(client):
    register(client)
    r = add(client, "Tee", "Top", photo=(BytesIO(b"not an image"), "x.png"))
    assert r.status_code == 400 and b"readable JPG" in r.data
    assert items(client) == []


def test_photo_rejects_gif(client):
    register(client)
    assert add(client, "Tee", "Top", photo=image_file("GIF", name="x.gif")).status_code == 400


def test_photo_too_many_pixels(client):
    register(client)
    r = add(client, "Tee", "Top", photo=image_file("PNG", size=(6000, 5000), mode="1"))
    assert r.status_code == 400 and b"25 megapixels" in r.data


def test_upload_too_large_413(client):
    register(client)
    r = add(client, "Tee", "Top", photo=(BytesIO(b"\0" * (7 * 1024 * 1024)), "big.png"))
    assert r.status_code == 413


# ---------- outfit picker ----------

def test_shuffle_missing_categories(client):
    register(client)
    add(client, "Tee", "Top")
    r = client.get("/?shuffle=1")
    assert b"Bottom, Shoes" in r.data
    assert "no-store" in r.headers["Cache-Control"]


def test_shuffle_single_outfit(client):
    register(client)
    add(client, "Tee", "Top", "White")
    add(client, "Jeans", "Bottom", "Blue")
    add(client, "Boots", "Shoes", "Brown")
    first = client.get("/?shuffle=1").data.decode()
    assert "Your Outfit" in first
    assert "only complete outfit" not in first
    second = client.get("/?shuffle=1").data.decode()
    assert "This is the only complete outfit" in second


def test_shuffle_never_repeats_consecutively(client):
    register(client)
    for n in range(3):
        add(client, f"Top{n}", "Top", "Black")
        add(client, f"Bottom{n}", "Bottom", "Black")
    add(client, "Shoe", "Shoes", "Black")
    prev = None
    for _ in range(30):
        cur = outfit_ids(client.get("/?shuffle=1").data.decode())
        assert cur != prev
        prev = cur


def test_shuffle_prefers_matching_colors(client):
    register(client)
    add(client, "Red Top", "Top", "Red")
    add(client, "Green Top", "Top", "Green")
    add(client, "Red Pants", "Bottom", "Red")
    add(client, "Red Shoes", "Shoes", "Red")
    html = client.get("/?shuffle=1").data.decode()
    assert "Red Top" in html.split("Your Outfit")[1].split("Add a clothing item")[0]


def test_delete_clears_last_outfit(client):
    register(client)
    add(client, "Tee", "Top")
    add(client, "Jeans", "Bottom")
    add(client, "Boots", "Shoes")
    client.get("/?shuffle=1")
    client.post(f"/clothes/{items(client)[0]['id']}/delete")
    with client.session_transaction() as s:
        assert "last_outfit_ids" not in s


def test_pick_outfit_unit():
    a = {"id": 1, "color": "Red"}
    b = {"id": 2, "color": "Green"}
    c = {"id": 3, "color": "Red"}
    d = {"id": 4, "color": "Red"}
    picked = closet.pick_outfit({"Top": [a, b], "Bottom": [c], "Shoes": [d]}, ())
    assert picked == (a, c, d)
    picked = closet.pick_outfit({"Top": [a, b], "Bottom": [c], "Shoes": [d]}, (1, 3, 4))
    assert picked == (b, c, d)


def test_color_pair_score():
    assert closet.color_pair_score("Red", "Red") == 1
    assert closet.color_pair_score("Red", "Black") == 1
    assert closet.color_pair_score("Red", "Green") == -1
    assert closet.color_pair_score(None, "Red") == 0


def test_explain_outfit():
    assert "too few tagged" in closet.explain_outfit([{"color": None}, {"color": "Red"}, {"color": None}])
    text = closet.explain_outfit([{"color": "Red"}, {"color": "Green"}, {"color": "Black"}])
    assert "neutral" in text and "red and green" in text
    text = closet.explain_outfit([{"color": "Red"}, {"color": "Red"}, {"color": None}])
    assert "unknown color" in text


def test_html_escapes_item_names(client):
    register(client)
    add(client, "<script>alert(1)</script>", "Top")
    html = client.get("/").data
    assert b"<script>alert(1)</script>" not in html
    assert b"&lt;script&gt;" in html


# ---------- regression tests for bugs found while debugging ----------

def test_stale_session_is_cleared_instead_of_500(client, tmp_path, monkeypatch):
    register(client)
    # Simulate the database being reset while the browser keeps its cookie.
    monkeypatch.setattr(closet, "database_path", tmp_path / "fresh.db")
    with closet.app.app_context():
        closet.init_db()
    r = client.get("/")
    assert b"Sign in or create an account" in r.data
    assert add(client, "Tee", "Top").status_code == 302  # redirect, not 500
    assert items(client) == []


def test_edit_error_renders_closet_page(client):
    register(client)
    add(client, "Tee", "Top")
    item_id = items(client)[0]["id"]
    r = client.post(f"/clothes/{item_id}/edit", data={"name": "", "category": "Top"})
    assert r.status_code == 400
    assert b"My Closet" in r.data and b'role="alert"' in r.data


def test_app_starts_without_secret_key():
    import subprocess, sys
    env = {k: v for k, v in os.environ.items() if k != "CLOSET_SECRET_KEY"}
    result = subprocess.run(
        [sys.executable, "-c", "import app; assert app.app.secret_key"],
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


# --- Password toggle, weather, ratings, photo checks ---

from PIL import ImageDraw, ImageEnhance, ImageFilter  # noqa: E402


def detailed_photo(blur=0, brightness=1.0):
    img = Image.new("RGB", (600, 600), (200, 190, 180))
    draw = ImageDraw.Draw(img)
    draw.rectangle((150, 80, 450, 330), fill=(30, 40, 120))
    draw.rectangle((190, 330, 410, 560), fill=(60, 60, 60))
    for x in range(0, 600, 24):
        draw.line((x, 0, x, 50), fill=(90, 90, 90), width=2)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    if brightness != 1.0:
        img = ImageEnhance.Brightness(img).enhance(brightness)
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def upload(data, name="outfit.jpg"):
    return (BytesIO(data), name)


def test_login_page_has_password_toggle(client):
    html = client.get("/").data.decode()
    assert 'data-password-toggle="password"' in html
    assert "password-toggle.js" in html


def test_weather_dropdown_lists_options(client):
    register(client)
    html = client.get("/").data.decode()
    for option in ("Sunny", "Rainy", "Snowy", "Windy", "Cold", "Hot", "Cloudy"):
        assert f'value="{option}"' in html


def test_weather_changes_the_pick(client):
    register(client)
    add(client, "White tee", "Top", "White")
    add(client, "Black jeans", "Bottom", "Black")
    add(client, "Black shorts", "Bottom", "Black")
    add(client, "Black boots", "Shoes", "Black")
    cold = client.get("/?shuffle=1&weather=Cold").data.decode()
    assert "Black jeans" in cold.split("Your Outfit")[1].split("Why this outfit")[0]
    hot = client.get("/?shuffle=1&weather=Hot").data.decode()
    assert "Black shorts" in hot.split("Your Outfit")[1].split("Why this outfit")[0]


def test_shuffle_shows_score_and_tips(client):
    register(client)
    add(client, "Red shirt", "Top", "Red")
    add(client, "Green shorts", "Bottom", "Green")
    add(client, "Sandals", "Shoes", "")
    html = client.get("/?shuffle=1&weather=Rainy").data.decode()
    assert 'class="score-number"' in html
    assert "How to make it better" in html
    assert "isn&#39;t great for rainy weather" in html


def test_unknown_weather_is_ignored(client):
    register(client)
    add(client, "Tee", "Top", "White")
    add(client, "Jeans", "Bottom", "Blue")
    add(client, "Sneakers", "Shoes", "White")
    assert client.get("/?shuffle=1&weather=Volcano").status_code == 200


def test_outfit_rating_scale():
    great = [
        {"name": "wool sweater", "category": "Top", "color": "Navy"},
        {"name": "jeans", "category": "Bottom", "color": "Black"},
        {"name": "boots", "category": "Shoes", "color": "Black"},
    ]
    poor = [
        {"name": "tank top", "category": "Top", "color": "Red"},
        {"name": "shorts", "category": "Bottom", "color": "Green"},
        {"name": "sandals", "category": "Shoes", "color": "Purple"},
    ]
    assert closet.outfit_rating(great, "Cold") == 100
    assert closet.outfit_rating(poor, "Cold") == 50
    assert 50 <= closet.outfit_rating(poor) < closet.outfit_rating(great) <= 100
    assert closet.rating_label(95) == "Great fit"
    assert closet.rating_label(65) == "Needs work"


def test_weather_fit_keywords():
    assert closet.weather_fit({"name": "Rain boots"}, "Rainy") == 1
    assert closet.weather_fit({"name": "Suede loafers"}, "Rainy") == -1
    assert closet.weather_fit({"name": "Plain shirt"}, "Rainy") == 0
    assert closet.weather_fit({"name": "Hoodies"}, "Cold") == 1


def test_photo_quality_checks():
    assert closet.photo_quality_issues(detailed_photo()) == []
    assert any("dark" in i for i in closet.photo_quality_issues(detailed_photo(brightness=0.2)))
    assert any("blurry" in i for i in closet.photo_quality_issues(detailed_photo(blur=5)))


def test_dark_closet_photo_saves_with_warning(client):
    register(client)
    r = add(client, "Shirt", "Top", "Red", upload(detailed_photo(brightness=0.2), "shirt.jpg"))
    assert r.status_code == 302
    html = client.get("/").data.decode()
    assert "Shirt was saved, but" in html and "too dark" in html


def fake_analysis(pieces, shows=True, problem=""):
    def analyze(_photo, _colors):
        return {"shows_clothing": shows, "pieces": pieces, "problem": problem}
    return analyze


def test_rate_full_outfit(client, monkeypatch):
    register(client)
    monkeypatch.setattr(closet.outfit_ai, "analyze_outfit_photo", fake_analysis([
        {"category": "Top", "name": "navy hoodie", "color": "Navy"},
        {"category": "Bottom", "name": "black jeans", "color": "Black"},
        {"category": "Shoes", "name": "white sneakers", "color": "White"},
    ]))
    r = client.post("/rate", data={"photo": upload(detailed_photo()), "weather": "Cold"},
                    content_type="multipart/form-data")
    html = r.data.decode()
    assert r.status_code == 200
    assert 'class="score-number">' in html
    assert "navy hoodie" in html and "rated for cold weather" in html


def test_rate_top_only_asks_before_rating(client, monkeypatch):
    register(client)
    add(client, "Black jeans", "Bottom", "Black")
    monkeypatch.setattr(closet.outfit_ai, "analyze_outfit_photo", fake_analysis([
        {"category": "Top", "name": "navy hoodie", "color": "Navy"},
    ]))
    html = client.post("/rate", data={"photo": upload(detailed_photo())},
                       content_type="multipart/form-data").data.decode()
    assert "only shows your top (navy hoodie)" in html
    assert "Yes, rate just this" in html
    assert 'class="score-number">' not in html

    pieces = re.search(r'name="pieces" value="([^"]+)"', html).group(1).replace("&#34;", '"')
    html = client.post("/rate/confirm", data={"pieces": pieces}).data.decode()
    assert 'class="score-number">' in html
    assert "Your Black jeans would complete it" in html
    assert "Add shoes to your closet" in html


def test_rate_confirm_rejects_garbage(client):
    register(client)
    assert client.post("/rate/confirm", data={"pieces": "not json"}).status_code == 400
    bad = '[{"category": "Hat", "name": "x", "color": "Red"}]'
    assert client.post("/rate/confirm", data={"pieces": bad}).status_code == 400


def test_rate_blocks_blurry_photo_unless_overridden(client, monkeypatch):
    register(client)
    calls = []
    def analyze(photo, colors):
        calls.append(1)
        return {"shows_clothing": True, "pieces": [
            {"category": "Top", "name": "tee", "color": "White"},
            {"category": "Bottom", "name": "jeans", "color": "Blue"},
        ], "problem": ""}
    monkeypatch.setattr(closet.outfit_ai, "analyze_outfit_photo", analyze)

    r = client.post("/rate", data={"photo": upload(detailed_photo(blur=5))},
                    content_type="multipart/form-data")
    assert r.status_code == 422 and "blurry" in r.data.decode() and not calls

    r = client.post("/rate", data={"photo": upload(detailed_photo(blur=5)), "ignore_quality": "1"},
                    content_type="multipart/form-data")
    assert r.status_code == 200 and calls


def test_rate_without_api_key_explains(client, monkeypatch):
    register(client)
    def unavailable(_photo, _colors):
        raise closet.outfit_ai.PhotoAnalysisUnavailable
    monkeypatch.setattr(closet.outfit_ai, "analyze_outfit_photo", unavailable)
    r = client.post("/rate", data={"photo": upload(detailed_photo())},
                    content_type="multipart/form-data")
    assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.data.decode()


def test_rate_no_clothing_found(client, monkeypatch):
    register(client)
    monkeypatch.setattr(closet.outfit_ai, "analyze_outfit_photo",
                        fake_analysis([], shows=False, problem="It's a photo of a dog."))
    r = client.post("/rate", data={"photo": upload(detailed_photo())},
                    content_type="multipart/form-data")
    assert r.status_code == 422 and "a photo of a dog" in r.data.decode()


def test_rate_requires_login(client):
    r = client.post("/rate", data={"photo": upload(detailed_photo())},
                    content_type="multipart/form-data")
    assert r.status_code == 302


def ids_by_name(client):
    return {item["name"]: item["id"] for item in items(client)}


def test_rate_from_closet_full_outfit(client):
    register(client)
    add(client, "Navy hoodie", "Top", "Navy")
    add(client, "Black jeans", "Bottom", "Black")
    add(client, "Brown boots", "Shoes", "Brown")
    ids = ids_by_name(client)
    html = client.post("/rate/closet", data={
        "top_id": ids["Navy hoodie"], "bottom_id": ids["Black jeans"],
        "shoes_id": ids["Brown boots"], "weather": "Cold",
    }).data.decode()
    assert 'class="score-number">100<' in html
    assert "You picked:" in html and "rated for cold weather" in html


def test_rate_from_closet_top_only_asks_first(client):
    register(client)
    add(client, "Navy hoodie", "Top", "Navy")
    add(client, "Black jeans", "Bottom", "Black")
    ids = ids_by_name(client)
    html = client.post("/rate/closet", data={"top_id": ids["Navy hoodie"]}).data.decode()
    assert "you only picked your top (Navy hoodie)" in html
    assert 'class="score-number">' not in html

    html = client.post("/rate/closet", data={"top_id": ids["Navy hoodie"], "confirmed": "1"}).data.decode()
    assert 'class="score-number">' in html
    assert "Your Black jeans would complete it" in html


def test_rate_from_closet_ignores_other_users_items(client):
    register(client, "alice")
    add(client, "Alice tee", "Top", "White")
    alice_id = ids_by_name(client)["Alice tee"]
    client.post("/logout")
    register(client, "bob")
    r = client.post("/rate/closet", data={"top_id": alice_id})
    assert r.status_code == 400 and "Alice tee" not in r.data.decode()


def test_rate_from_closet_needs_a_pick(client):
    register(client)
    assert client.post("/rate/closet", data={}).status_code == 400


def test_photo_rating_hidden_without_api_key(client, monkeypatch):
    register(client)
    add(client, "Tee", "Top", "White")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    html = client.get("/").data.decode()
    assert "Rate my outfit" in html and "rate a photo" not in html
    assert "API key" not in html

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert "rate a photo" in client.get("/").data.decode()


# --- Live weather (Open-Meteo calls are faked) ---

import weather as live_weather  # noqa: E402


def forecast(feels=40, code=61, rain=[90] * 12, wind=8, hourly_feels=None, hourly_codes=None):
    hourly_feels = hourly_feels or [feels] * 12
    hourly_codes = hourly_codes or [code] * 12
    return {
        "current": {"temperature_2m": feels + 3, "apparent_temperature": feels,
                    "weather_code": code, "wind_speed_10m": wind},
        "hourly": {"time": [f"T{i}" for i in range(12)], "apparent_temperature": hourly_feels,
                   "precipitation_probability": rain, "weather_code": hourly_codes,
                   "wind_speed_10m": [wind] * 12},
    }


@pytest.fixture
def fake_weather(monkeypatch):
    """Replace the network call; tests set state["forecast"] or state["down"]."""
    state = {"forecast": forecast(), "down": False, "calls": 0}
    live_weather._cache.clear()
    live_weather._failures.clear()

    def get_json(url, params):
        state["calls"] += 1
        if state["down"]:
            raise live_weather.WeatherError("Couldn't reach the weather service. Pick the weather manually for now.")
        if url == live_weather.GEOCODE_URL:
            if params["name"].lower() == "nowhere":
                return {}
            return {"results": [{"name": "Newark", "admin1": "New Jersey", "country_code": "US",
                                 "latitude": 40.73, "longitude": -74.17}]}
        return state["forecast"]

    monkeypatch.setattr(live_weather, "_get_json", get_json)
    return state


def weather_from(**kwargs):
    live_weather._cache.clear()
    live_weather._failures.clear()
    return live_weather.get_weather(1.0, 2.0)


def test_get_weather_returns_agreed_fields(fake_weather):
    data = weather_from()
    for field in ("feels_like_temp", "rain_chance", "wind_speed", "hourly"):
        assert field in data
    assert len(data["hourly"]) == 12
    assert {"feels_like_temp", "rain_chance", "wind_speed"} <= set(data["hourly"][0])


def test_get_weather_is_cached(fake_weather):
    weather_from()
    calls = fake_weather["calls"]
    live_weather.get_weather(1.0, 2.0)
    assert fake_weather["calls"] == calls


def test_conditions_cover_the_test_scenarios(fake_weather):
    fake_weather["forecast"] = forecast(feels=38, code=61)
    assert live_weather.conditions(weather_from()) == ("Rainy", "Cold")
    fake_weather["forecast"] = forecast(feels=90, code=0, rain=[0] * 12)
    assert live_weather.conditions(weather_from()) == ("Hot",)
    fake_weather["forecast"] = forecast(feels=25, code=73, rain=[80] * 12)
    assert live_weather.conditions(weather_from()) == ("Snowy", "Cold")
    fake_weather["forecast"] = forecast(feels=60, code=3, rain=[0] * 12, wind=28)
    assert live_weather.conditions(weather_from()) == ("Windy",)
    fake_weather["forecast"] = forecast(feels=60, code=3, rain=[10] * 12)
    assert live_weather.conditions(weather_from()) == ("Cloudy",)
    fake_weather["forecast"] = forecast(feels=65, code=0, rain=[0] * 12)
    assert live_weather.conditions(weather_from()) == ("Sunny",)


def test_advice_for_cold_morning_warm_afternoon_and_rain_later(fake_weather):
    fake_weather["forecast"] = forecast(
        feels=42, code=1, rain=[0, 0, 0, 0, 70, 80, 0, 0, 0, 0, 0, 0],
        hourly_feels=[42, 45, 50, 55, 60, 64, 66, 66, 64, 60, 55, 50], hourly_codes=[1] * 12,
    )
    notes = " ".join(live_weather.advice(weather_from()))
    assert "from 42°F to 66°F" in notes and "layer" in notes
    assert "likely later" in notes


def test_multiple_conditions_scoring():
    assert closet.weather_fit({"name": "Linen shorts"}, ("Rainy", "Cold")) == -1
    assert closet.weather_fit({"name": "Rain boots"}, ("Rainy", "Cold")) == 1
    assert closet.weather_text(("Rainy", "Cold")) == "rainy, cold"


def test_set_city_shows_weather_card_and_live_option(client, fake_weather):
    register(client)
    assert "Get live weather" in client.get("/").data.decode()
    r = client.post("/location", data={"city": "Newark"})
    assert r.status_code == 302
    html = client.get("/").data.decode()
    assert "Weather in Newark, New Jersey, US" in html
    assert "Dressing for:</strong> Rainy, Cold" in html
    assert '<option value="live" selected>' in html


def test_shuffle_with_live_weather_picks_for_it(client, fake_weather):
    register(client)
    client.post("/location", data={"city": "Newark"})
    add(client, "White tee", "Top", "White")
    add(client, "Black jeans", "Bottom", "Black")
    add(client, "Black shorts", "Bottom", "Black")
    add(client, "Black rain boots", "Shoes", "Black")
    html = client.get("/?shuffle=1&weather=live").data.decode()
    outfit = html.split("Your Outfit")[1].split("Why this outfit")[0]
    assert "for rainy, cold weather" in outfit
    assert "Black jeans" in outfit


def test_browser_location_is_saved(client, fake_weather):
    register(client)
    assert client.post("/location", data={"latitude": "40.7", "longitude": "-74.1"}).status_code == 302
    assert "Weather in your current location" in client.get("/").data.decode()


def test_bad_locations_are_rejected(client, fake_weather):
    register(client)
    assert client.post("/location", data={"city": "nowhere"}).status_code == 404
    assert client.post("/location", data={"city": ""}).status_code == 400
    assert client.post("/location", data={"latitude": "500", "longitude": "0"}).status_code == 400
    assert client.post("/location", data={"latitude": "nan", "longitude": "0"}).status_code == 400
    assert client.post("/location", data={"latitude": "abc", "longitude": "0"}).status_code == 400


def test_weather_service_down_keeps_app_working(client, fake_weather):
    register(client)
    client.post("/location", data={"city": "Newark"})
    fake_weather["down"] = True
    live_weather._cache.clear()
    calls_before = fake_weather["calls"]
    add(client, "Tee", "Top", "White")
    add(client, "Jeans", "Bottom", "Blue")
    add(client, "Sneakers", "Shoes", "White")
    html = client.get("/?shuffle=1&weather=live").data.decode()
    assert "Couldn&#39;t reach the weather service" in html
    assert 'class="score-number"' in html
    # The failure is remembered, so later page loads don't wait on the service again.
    client.get("/")
    client.get("/")
    assert fake_weather["calls"] - calls_before == 1
    assert client.post("/location", data={"city": "Paris"}).status_code == 502


def test_rate_closet_with_live_weather(client, fake_weather):
    register(client)
    client.post("/location", data={"city": "Newark"})
    add(client, "Linen shorts", "Bottom", "Beige")
    add(client, "Gray hoodie", "Top", "Gray")
    ids = ids_by_name(client)
    html = client.post("/rate/closet", data={
        "top_id": ids["Gray hoodie"], "bottom_id": ids["Linen shorts"], "weather": "live",
    }).data.decode()
    assert "rated for rainy, cold weather" in html
    assert "Linen shorts isn&#39;t great for rainy, cold weather" in html
    assert "Add shoes to your closet" in html


# --- Photo color detection and editing photos ---

def garment_photo(rgb, background=(245, 245, 245)):
    img = Image.new("RGB", (300, 300), background)
    img.paste(Image.new("RGB", (200, 200), rgb), (50, 50))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("rgb, expected", [
    ((40, 55, 110), "Navy"), ((40, 40, 45), "Black"), ((110, 70, 40), "Brown"),
    ((190, 170, 130), "Beige"), ((200, 30, 40), "Red"), ((40, 140, 60), "Green"),
    ((70, 100, 150), "Blue"), ((128, 128, 128), "Gray"), ((240, 160, 190), "Pink"),
    ((110, 50, 150), "Purple"), ((230, 120, 30), "Orange"), ((230, 200, 40), "Yellow"),
])
def test_detect_photo_color(rgb, expected):
    assert closet.detect_photo_color(garment_photo(rgb)) == expected


def test_detect_white_shirt_on_light_background():
    assert closet.detect_photo_color(garment_photo((250, 250, 250), background=(200, 205, 215))) == "White"


def test_detect_returns_none_for_mixed_colors():
    img = Image.new("RGB", (300, 300), (245, 245, 245))
    for i, rgb in enumerate([(200, 30, 40), (40, 140, 60), (40, 60, 200), (230, 200, 40)]):
        img.paste(Image.new("RGB", (50, 200), rgb), (50 + i * 50, 50))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    assert closet.detect_photo_color(buf.getvalue()) is None


def test_unknown_color_is_read_from_photo(client):
    register(client)
    add(client, "Hoodie", "Top", "", (BytesIO(garment_photo((40, 55, 110))), "hoodie.jpg"))
    assert items(client)[0]["color"] == "Navy"
    assert "read the color of Hoodie from the photo as Navy" in client.get("/").data.decode()


def test_chosen_color_is_never_overwritten(client):
    register(client)
    add(client, "Hoodie", "Top", "Red", (BytesIO(garment_photo((40, 55, 110))), "hoodie.jpg"))
    assert items(client)[0]["color"] == "Red"


def edit(client, item_id, **data):
    return client.post(f"/clothes/{item_id}/edit", data=data, content_type="multipart/form-data")


def test_add_replace_and_remove_photo_when_editing(client):
    register(client)
    add(client, "Tee", "Top", "White")
    item_id = items(client)[0]["id"]
    assert client.get(f"/clothes/{item_id}/photo").status_code == 404

    edit(client, item_id, name="Tee", category="Top", color="White",
         photo=(BytesIO(garment_photo((250, 250, 250))), "tee.jpg"))
    first = client.get(f"/clothes/{item_id}/photo").data
    assert first

    edit(client, item_id, name="Tee", category="Top", color="White",
         photo=(BytesIO(garment_photo((200, 30, 40))), "tee2.jpg"))
    assert client.get(f"/clothes/{item_id}/photo").data != first

    edit(client, item_id, name="Tee", category="Top", color="White", remove_photo="1")
    assert client.get(f"/clothes/{item_id}/photo").status_code == 404


def test_edit_with_bad_photo_changes_nothing(client):
    register(client)
    add(client, "Tee", "Top", "White")
    item_id = items(client)[0]["id"]
    r = edit(client, item_id, name="Renamed", category="Top", color="White",
             photo=(BytesIO(b"not an image"), "x.jpg"))
    assert r.status_code == 400
    assert items(client)[0]["name"] == "Tee"


def test_edit_photo_reads_color_when_unknown(client):
    register(client)
    add(client, "Pants", "Bottom", "")
    item_id = items(client)[0]["id"]
    edit(client, item_id, name="Pants", category="Bottom", color="",
         photo=(BytesIO(garment_photo((40, 40, 45))), "pants.jpg"))
    assert items(client)[0]["color"] == "Black"


def test_cannot_edit_photo_of_someone_elses_item(client):
    register(client, "alice")
    add(client, "Tee", "Top", "White")
    item_id = items(client)[0]["id"]
    client.post("/logout")
    register(client, "bob")
    r = edit(client, item_id, name="Tee", category="Top", color="White",
             photo=(BytesIO(garment_photo((200, 30, 40))), "x.jpg"))
    assert r.status_code == 404
    with closet.app.app_context():
        assert closet.get_db().execute("SELECT COUNT(*) FROM clothing_photos").fetchone()[0] == 0


def test_edit_form_has_photo_controls(client):
    register(client)
    add(client, "Tee", "Top", "White", (BytesIO(garment_photo((250, 250, 250))), "tee.jpg"))
    html = client.get("/").data.decode()
    assert "Replace photo" in html and 'name="remove_photo"' in html
    assert 'id="photo-preview"' in html
