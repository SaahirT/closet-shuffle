"""Ask Claude which clothing pieces appear in an outfit photo.

Needs Claude API credentials (for example ANTHROPIC_API_KEY). Without them,
analyze_outfit_photo raises PhotoAnalysisUnavailable and the rest of the app
keeps working.
"""

import base64
import json
import os

import anthropic

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """\
You look at one photo for an outfit-rating app and list the clothing pieces \
the person is wearing or showing.

Categories:
- Top: shirts, t-shirts, sweaters, hoodies, jackets, coats. A dress or \
jumpsuit counts as both: list it once as Top and once as Bottom.
- Bottom: pants, jeans, shorts, skirts.
- Shoes: any footwear.

Only list a piece when you can actually see it. If the photo is cut off at \
the waist, do not guess the bottom or shoes. List at most one piece per \
category; if there are layers, choose the outermost one.

For each piece give a short name of two to four lowercase words that \
includes the garment type, such as "navy hoodie" or "white canvas sneakers", \
and the closest color from the allowed list, or "Unknown" if you cannot tell.

Set shows_clothing to false if the photo does not show clothing. Use problem \
for one short sentence when lighting, blur or framing keeps you from seeing \
the pieces clearly; otherwise set it to an empty string."""


def is_configured():
    """True when Claude credentials are available, so photo rating can be offered."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class PhotoAnalysisUnavailable(Exception):
    """Claude is not configured, so photo analysis cannot run."""


class PhotoAnalysisError(Exception):
    """Claude was reached but could not analyze this photo."""


def _schema(colors):
    return {
        "type": "object",
        "properties": {
            "shows_clothing": {"type": "boolean"},
            "pieces": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "category": {"type": "string", "enum": ["Top", "Bottom", "Shoes"]},
                        "name": {"type": "string"},
                        "color": {"type": "string", "enum": [*colors, "Unknown"]},
                    },
                    "required": ["category", "name", "color"],
                    "additionalProperties": False,
                },
            },
            "problem": {"type": "string"},
        },
        "required": ["shows_clothing", "pieces", "problem"],
        "additionalProperties": False,
    }


def analyze_outfit_photo(jpeg_bytes, colors):
    """Return {"shows_clothing": bool, "pieces": [...], "problem": str}."""
    client = anthropic.Anthropic()
    image = base64.standard_b64encode(jpeg_bytes).decode("ascii")

    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": _schema(colors)},
            },
            system=SYSTEM_PROMPT,
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": image},
                    },
                    {"type": "text", "text": "List the clothing pieces in this photo."},
                ],
            }],
        )
    except TypeError as error:
        # The SDK raises TypeError when it finds no credentials at all.
        raise PhotoAnalysisUnavailable from error
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
        raise PhotoAnalysisUnavailable from error
    except anthropic.RateLimitError as error:
        raise PhotoAnalysisError("Photo analysis is busy. Try again in a minute.") from error
    except anthropic.APIStatusError as error:
        raise PhotoAnalysisError("Photo analysis failed. Try again.") from error
    except anthropic.APIConnectionError as error:
        raise PhotoAnalysisError("Couldn't reach the photo analysis service.") from error

    if response.stop_reason != "end_turn":
        raise PhotoAnalysisError("Photo analysis couldn't read this photo. Try another one.")

    text = next((block.text for block in response.content if block.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise PhotoAnalysisError("Photo analysis returned an unexpected answer.") from error
