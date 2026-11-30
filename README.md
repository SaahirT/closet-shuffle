# Closet Shuffle

Closet Shuffle is a Flask app for saving clothes and generating color-matched outfits. Create an account, add items to your closet, and click **Pick My Outfit** to get a top, a bottom, and a pair of shoes.

## Run locally

### 1. Install Git and Python

You’ll need Git and Python 3.12 or newer. Open Terminal, Windows PowerShell, or the integrated terminal in VS Code.

### 2. Download the repository

Run these commands from the folder where you want to keep the project:

```sh
git clone https://github.com/SaahirT/closet-shuffle.git
cd closet-shuffle
```

You can also open the [GitHub repository](https://github.com/SaahirT/closet-shuffle), select **Code → Download ZIP**, and unzip it. If you use the ZIP, open a terminal in the extracted folder that contains `app.py` and `requirements.txt`, then continue to step 3.

### 3. Set up and start the app

Run the commands for your operating system from the project folder.

**macOS or Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export CLOSET_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python -m flask --app app run --port 8000
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:CLOSET_SECRET_KEY = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))")
.\.venv\Scripts\python.exe -m flask --app app run --port 8000
```

### 4. Open the app

Keep the terminal running and open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser. Click **Create account**, then add at least one top, one bottom, and one pair of shoes. You can add a color and photo to each item. Click **Pick My Outfit** to try it.

The app creates its SQLite database automatically at `instance/closet.db`. It stores your local account, clothes, and photos there.

## Stop or restart the app

Press **Ctrl+C** in the terminal to stop Flask. To restart from the same terminal, rerun the last command from step 3. In a new terminal, return to the project folder, activate the virtual environment if you’re on macOS or Linux, set `CLOSET_SECRET_KEY` again, and rerun the start command. You only need to recreate the environment or reinstall dependencies if you removed it or the project’s dependencies changed.

If Flask reports that port 8000 is already in use, replace `--port 8000` with `--port 8001` and open [http://127.0.0.1:8001](http://127.0.0.1:8001).

## How it was built

Closet Shuffle uses a Python Flask backend and a browser interface built with HTML, CSS, and Jinja templates. The browser sends `GET /` to display the closet and `GET /?shuffle=1` to request an outfit. Forms send `POST` requests to add, edit, or delete clothing items. Flask reads or updates the database and sends the rendered page back to the browser.

SQLite stores user accounts, clothing items, and uploaded photos in `instance/closet.db`. Each item is linked to its owner by a `user_id`. Users register with a username and password. The app stores a password hash and uses a login session to make sure users can only view or change items in their own closet.

The outfit picker scores color combinations across one top, one bottom, and one pair of shoes. It explains why it chose an outfit and skips the previous combination when another is available.