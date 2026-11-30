import os
import sqlite3
from io import BytesIO
from pathlib import Path
from random import choice

from flask import Flask, Response, abort, g, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFProtect
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["CLOSET_SECRET_KEY"]
MAX_PHOTO_SIZE = 5 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024
CSRFProtect(app)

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


with app.app_context():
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
            category TEXT NOT NULL CHECK (category IN ('Top', 'Bottom', 'Shoes'))
        );

        CREATE TABLE IF NOT EXISTS clothing_photos (
            item_id INTEGER PRIMARY KEY REFERENCES clothes(id) ON DELETE CASCADE,
            data BLOB NOT NULL
        );
    """)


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


@app.get("/")
def home():
    return render_closet()


def render_closet(error=None, draft_name="", draft_category=""):
    user_id = session.get("user_id")
    clothes = []
    outfit = []
    missing_categories = []

    if user_id is not None:
        clothes = get_db().execute(
            """
            SELECT id, name, category, EXISTS (
                SELECT 1 FROM clothing_photos WHERE item_id = clothes.id
            ) AS has_photo
            FROM clothes WHERE user_id = ? ORDER BY id
            """,
            (user_id,),
        ).fetchall()

        if request.args.get("shuffle") == "1":
            items_by_category = {"Top": [], "Bottom": [], "Shoes": []}

            for item in clothes:
                items_by_category[item["category"]].append(item)

            missing_categories = [
                category for category, items in items_by_category.items() if not items
            ]

            if not missing_categories:
                outfit = [choice(items) for items in items_by_category.values()]

    return render_template(
        "index.html",
        clothes=clothes,
        outfit=outfit,
        missing_categories=missing_categories,
        error=error,
        draft_name=draft_name,
        draft_category=draft_category,
    )


@app.post("/clothes")
def add_clothing():
    user_id = session.get("user_id")
    if user_id is None:
        return redirect(url_for("home"))

    name = request.form.get("name", "").strip()
    category = request.form.get("category", "")

    if not 1 <= len(name) <= 80 or category not in ("Top", "Bottom", "Shoes"):
        return render_closet(
            "Enter an item name of 1–80 characters and choose a category.",
            name[:80],
            category,
        ), 400

    try:
        photo = read_photo(request.files.get("photo"))
    except ValueError as error:
        return render_closet(str(error), name, category), 400

    db = get_db()
    with db:
        item = db.execute(
            "INSERT INTO clothes (user_id, name, category) VALUES (?, ?, ?)",
            (user_id, name, category),
        )
        if photo is not None:
            db.execute(
                "INSERT INTO clothing_photos (item_id, data) VALUES (?, ?)",
                (item.lastrowid, photo),
            )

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

    if not 1 <= len(name) <= 80 or category not in ("Top", "Bottom", "Shoes"):
        abort(400, description="Enter an item name and choose a valid category.")

    db = get_db()
    with db:
        result = db.execute(
            "UPDATE clothes SET name = ?, category = ? WHERE id = ? AND user_id = ?",
            (name, category, item_id, user_id),
        )
        if result.rowcount == 0:
            abort(404)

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