"""
HealDeal v2.0 — Flask REST API Backend
B.Tech Capstone Project

Run:
    pip install -r requirements.txt
    python backend/app.py

API Base: http://localhost:5000/api
"""

from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
import pandas as pd
import numpy as np
import sys, secrets
from pathlib import Path
import requests

# ── Path setup ─────────────────────────────────────────
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from ml.ces_engine import CESEngine, haversine_km
from ml.sentiment  import analyze_text, extract_keywords, analyze_reviews_column
from utils.geocoder import geocode_smart
from utils.auth import (register, login, get_user, add_xp,
                         save_favorite, remove_favorite, append_search)
from backend.config import Settings

# ── App Init ────────────────────────────────────────────
app = Flask(__name__,
            static_folder=str(ROOT / "frontend"),
            static_url_path="")
app.config["SECRET_KEY"] = Settings.SECRET_KEY

if Settings.CORS_ORIGINS.strip() == "*":
    cors_origins = "*"
else:
    cors_origins = [o.strip() for o in Settings.CORS_ORIGINS.split(",") if o.strip()]

CORS(app, resources={r"/api/*": {"origins": cors_origins}})

# ── In-memory token store {token: username} ─────────────
_TOKENS: dict[str, str] = {}


# ─────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────
def _require_auth():
    """Extract token from header and return username or None."""
    auth = request.headers.get("Authorization", "")
    token = auth.replace("Bearer ", "").strip()
    return _TOKENS.get(token)


def _ok(data=None, **kwargs):
    return jsonify({"ok": True, "data": data or {}, **kwargs})


def _err(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


@app.before_request
def _load_data_once():
    if not hasattr(app, "_df_loaded"):
        _load_df()
        app._df_loaded = True


def _load_df():
    path = ROOT / "data" / "hospitals.csv"
    if not path.exists():
        app._df = pd.DataFrame()
        return
    df = pd.read_csv(path)
    if "reviews" in df.columns:
        df["sentiment_score"] = analyze_reviews_column(df["reviews"])
    for c in ["avg_rating", "avg_cost_for_procedure", "latitude",
              "longitude", "bed_count", "num_reviews", "sentiment_score"]:
        if c not in df.columns:
            df[c] = 0
    app._df = df


def _df():
    return getattr(app, "_df", pd.DataFrame())


# ─────────────────────────────────────────────────────────
#  AUTH ROUTES
# ─────────────────────────────────────────────────────────
@app.route("/api/auth/register", methods=["POST"])
def api_register():
    body = request.json or {}
    ok, msg = register(body.get("username",""), body.get("password",""), body.get("email",""))
    return _ok({"message": msg}) if ok else _err(msg)


@app.route("/api/auth/login", methods=["POST"])
def api_login():
    body = request.json or {}
    ok, msg, udata = login(body.get("username",""), body.get("password",""))
    if not ok:
        return _err(msg, 401)
    token = secrets.token_hex(32)
    canonical_username = udata.get("username", body.get("username", ""))
    _TOKENS[token] = canonical_username
    udata_safe = {k: v for k, v in udata.items() if k != "password_hash"}
    return _ok({"token": token, "user": udata_safe})


@app.route("/api/auth/profile", methods=["GET"])
def api_profile():
    username = _require_auth()
    if not username:
        return _err("Unauthorized", 401)
    udata = get_user(username)
    udata_safe = {k: v for k, v in udata.items() if k != "password_hash"}
    return _ok(udata_safe)


@app.route("/api/auth/logout", methods=["POST"])
def api_logout():
    auth = request.headers.get("Authorization", "")
    token = auth.replace("Bearer ", "").strip()
    _TOKENS.pop(token, None)
    return _ok({"message": "Logged out."})


# ─────────────────────────────────────────────────────────
#  HOSPITAL ROUTES
# ─────────────────────────────────────────────────────────
@app.route("/api/hospitals/search", methods=["POST"])
def api_search():
    body       = request.json or {}
    location   = body.get("location", "").strip()
    specialty  = body.get("specialty", "Any")
    tier       = body.get("tier", "Any")
    insurance  = body.get("insurance", "Any")
    max_km     = float(body.get("max_km", 50))
    acc_only   = bool(body.get("accredited_only", False))
    use_ml     = bool(body.get("use_ml", True))
    weights    = body.get("weights", {"cost": 0.40, "rating": 0.30,
                                      "distance": 0.20, "sentiment": 0.10})
    page       = int(body.get("page", 1))
    per_page   = int(body.get("per_page", 15))

    if not location:
        return _err("Location is required.")

    geo = geocode_smart(location)
    if geo is None:
        return _err("Could not resolve location. Try a major city name.")

    user_lat, user_lon = geo["lat"], geo["lon"]

    df = _df().copy()
    if df.empty:
        return _err("Dataset not loaded. Run generate_dataset.py first.")

    # ── Filters ──
    if specialty != "Any":
        df = df[df["primary_specialty"].str.lower() == specialty.lower()]
    if tier != "Any":
        df = df[df["tier"] == tier]
    if acc_only:
        df = df[df["accredited"].astype(str).str.lower() == "true"]
    if insurance != "Any":
        df = df[df["insurance_accepted"].str.contains(insurance, na=False)]

    # ── Distance ──
    df["distance_km"] = df.apply(
        lambda r: haversine_km(user_lat, user_lon, r["latitude"], r["longitude"]), axis=1
    )
    df = df[df["distance_km"] <= max_km].copy()

    if df.empty:
        return _ok({"hospitals": [], "total": 0, "location": geo, "page": page})

    # ── ML Cost Prediction ──
    predicted_costs = None
    if use_ml:
        try:
            from ml.cost_model import predict_cost, load_model, train
            try:
                predicted_costs = predict_cost(df)
            except Exception:
                train()
                predicted_costs = predict_cost(df)
        except Exception:
            pass

    # ── CES Scoring ──
    engine = CESEngine(weights)
    scored = engine.score(df, user_lat, user_lon, predicted_costs)

    # ── Pagination ──
    total = len(scored)
    start = (page - 1) * per_page
    end   = start + per_page
    page_df = scored.iloc[start:end].copy()

    # ── Serialise ──
    cols = ["hospital_id", "name", "city", "primary_specialty", "tier",
            "pred_cost", "avg_cost_for_procedure", "avg_rating",
            "distance_km", "sentiment_score", "bed_count",
            "accredited", "insurance_accepted", "primary_procedure",
            "latitude", "longitude", "CES", "percentile_rank",
            "cost_n", "rating_n", "dist_n", "sent_n"]
    cols = [c for c in cols if c in page_df.columns]
    records = page_df[cols].replace({np.nan: None}).to_dict(orient="records")

    # ── Save to history ──
    username = _require_auth()
    if username:
        append_search(username, {"location": location, "specialty": specialty,
                                 "results": total, "top": records[0]["name"] if records else ""})
        add_xp(username, 10)

    return _ok({
        "hospitals": records,
        "total": total,
        "pages": int(np.ceil(total / per_page)),
        "page": page,
        "location": geo,
        "summary": {
            "min_cost": float(scored["pred_cost"].min()),
            "avg_cost": float(scored["pred_cost"].mean()),
            "max_rating": float(scored["avg_rating"].max()),
            "nearest_km": float(scored["distance_km"].min()),
        }
    })


@app.route("/api/hospitals/<hospital_id>", methods=["GET"])
def api_hospital_detail(hospital_id):
    df = _df()
    row = df[df["hospital_id"] == hospital_id]
    if row.empty:
        return _err("Hospital not found", 404)
    rec = row.iloc[0].replace({np.nan: None}).to_dict()
    # Sentiment per review
    if "reviews" in rec and rec["reviews"]:
        parts = str(rec["reviews"]).split("|")
        rec["review_details"] = [
            {"text": r.strip(), **analyze_text(r)} for r in parts if r.strip()
        ]
        rec["keywords"] = extract_keywords(rec["reviews"])
    return _ok(rec)


@app.route("/api/hospitals/meta", methods=["GET"])
def api_meta():
    df = _df()
    return _ok({
        "total": len(df),
        "cities": sorted(df["city"].dropna().unique().tolist()) if not df.empty else [],
        "specialties": sorted(df["primary_specialty"].dropna().unique().tolist()) if not df.empty else [],
        "tiers": ["Any", "Premium", "Mid-Range", "Budget"],
        "insurances": ["Any", "Ayushman Bharat", "CGHS", "ESIC",
                       "Star Health", "HDFC ERGO", "New India Assurance",
                       "Bajaj Allianz", "Max Bupa"],
    })


# ─────────────────────────────────────────────────────────
#  FAVORITES ROUTES
# ─────────────────────────────────────────────────────────
@app.route("/api/user/favorites", methods=["GET"])
def api_get_favorites():
    username = _require_auth()
    if not username:
        return _err("Unauthorized", 401)
    udata = get_user(username)
    return _ok(udata.get("favorites", []))


@app.route("/api/user/favorites", methods=["POST"])
def api_add_favorite():
    username = _require_auth()
    if not username:
        return _err("Unauthorized", 401)
    hospital = request.json or {}
    ok, msg = save_favorite(username, hospital)
    if ok:
        add_xp(username, 30)
    return _ok({"message": msg}) if ok else _err(msg)


@app.route("/api/user/favorites/<hospital_id>", methods=["DELETE"])
def api_remove_favorite(hospital_id):
    username = _require_auth()
    if not username:
        return _err("Unauthorized", 401)
    remove_favorite(username, hospital_id)
    return _ok({"message": "Removed."})


# ─────────────────────────────────────────────────────────
#  HISTORY & ANALYTICS
# ─────────────────────────────────────────────────────────
@app.route("/api/user/history", methods=["GET"])
def api_history():
    username = _require_auth()
    if not username:
        return _err("Unauthorized", 401)
    udata = get_user(username)
    return _ok(udata.get("search_history", []))


@app.route("/api/analytics/overview", methods=["GET"])
def api_analytics():
    df = _df()
    if df.empty:
        return _ok({})
    by_city = df.groupby("city").agg(
        count=("hospital_id", "count"),
        avg_cost=("avg_cost_for_procedure", "mean"),
        avg_rating=("avg_rating", "mean"),
    ).reset_index().to_dict(orient="records")
    by_specialty = df.groupby("primary_specialty").agg(
        count=("hospital_id", "count"),
        avg_cost=("avg_cost_for_procedure", "mean"),
    ).reset_index().sort_values("count", ascending=False).head(10).to_dict(orient="records")
    return _ok({
        "total_hospitals": len(df),
        "total_cities":    df["city"].nunique(),
        "total_specialties": df["primary_specialty"].nunique(),
        "avg_rating":      round(float(df["avg_rating"].mean()), 2),
        "avg_cost":        round(float(df["avg_cost_for_procedure"].mean()), 0),
        "by_city":         by_city,
        "by_specialty":    by_specialty,
        "tier_dist":       df["tier"].value_counts().to_dict(),
        "sentiment_dist":  {
            "positive": int((df["sentiment_score"] > 0.6).sum()),
            "neutral":  int(((df["sentiment_score"] >= 0.45) & (df["sentiment_score"] <= 0.6)).sum()),
            "negative": int((df["sentiment_score"] < 0.45).sum()),
        }
    })


@app.route("/api/health", methods=["GET"])
def api_health():
    return _ok({
        "service": "healdeal-backend",
        "status": "healthy",
        "dataset_loaded": not _df().empty,
        "chat_provider": "gemini",
    })


def _normalize_model_name(model_name: str) -> str:
    model_name = str(model_name or "").strip()
    if model_name.startswith("models/"):
        return model_name.split("models/", 1)[1]
    return model_name


def _resolve_gemini_model(api_key: str, requested_model: str) -> str:
    """Resolve a valid Gemini model that supports generateContent.

    Uses ListModels to avoid hard failures when model aliases are retired.
    """
    requested = _normalize_model_name(requested_model) or "gemini-2.0-flash"
    list_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"

    try:
        resp = requests.get(list_url, timeout=Settings.CHAT_TIMEOUT_SECONDS)
        if resp.status_code >= 400:
            return requested

        models = resp.json().get("models", [])
        available = []
        for model in models:
            methods = model.get("supportedGenerationMethods", []) or []
            if "generateContent" not in methods:
                continue
            normalized = _normalize_model_name(model.get("name", ""))
            if normalized:
                available.append(normalized)

        if not available:
            return requested

        if requested in available:
            return requested

        preferred = [
            "gemini-2.0-flash-lite",
            "gemini-2.0-flash",
            "gemini-2.5-flash",
            "gemini-1.5-flash",
            "gemini-1.5-pro",
        ]
        for name in preferred:
            if name in available:
                return name

        flash_models = sorted([m for m in available if "flash" in m])
        if flash_models:
            return flash_models[0]

        return sorted(available)[0]
    except Exception:
        return requested


def _format_gemini_error(resp: requests.Response, model_name: str) -> str:
    """Return concise user-facing Gemini API error details."""
    try:
        payload = resp.json()
        err = payload.get("error", {})
        status = err.get("status", "UNKNOWN")
        message = err.get("message", "Gemini request failed.")

        if resp.status_code == 429 or status == "RESOURCE_EXHAUSTED":
            retry_hint = ""
            for item in err.get("details", []):
                if item.get("@type", "").endswith("RetryInfo"):
                    delay = item.get("retryDelay", "")
                    if delay:
                        retry_hint = f" Retry after about {delay}."
                    break
            return (
                f"Gemini quota exceeded for model '{model_name}'."
                " Check your API quota/billing in Google AI Studio."
                f"{retry_hint}"
            )

        return f"Gemini API error ({status}, model: {model_name}): {message}"
    except Exception:
        return f"Gemini API error ({resp.status_code}, model: {model_name})."


def _offline_healbot_reply(user_text: str) -> str:
    """Provide a helpful fallback when LLM quota/API is unavailable."""
    q = (user_text or "").strip().lower()
    if not q:
        return (
            "I can help with hospital costs, CES score, specialties, and insurance in India. "
            "Tell me your city and what treatment you need."
        )

    if "ces" in q or "cost-effectiveness" in q:
        return (
            "CES combines cost, distance, rating, and sentiment into one score. "
            "Lower CES is better. If budget is priority, increase cost weight; if quality matters more, increase rating weight."
        )

    if "cost" in q or "price" in q or "surgery" in q or "treatment" in q:
        return (
            "Costs vary by city, hospital tier, and case complexity. "
            "Use HealDeal search for your city and compare top options by predicted cost, rating, and distance. "
            "For final pricing, call hospital billing with diagnosis details and room category."
        )

    if "insurance" in q or "ayushman" in q or "cghs" in q or "esic" in q:
        return (
            "Before admission, confirm cashless eligibility, procedure coverage, and pre-authorization rules with your insurer and hospital desk. "
            "Keep policy number, ID proof, and doctor prescription ready."
        )

    if "heart" in q or "cardio" in q or "chest" in q:
        return "For heart-related concerns, start with Cardiology. For severe chest pain or breathing trouble, seek emergency care immediately and call 108."

    if "bone" in q or "knee" in q or "joint" in q or "fracture" in q:
        return "For bone or joint problems, Orthopedics is usually the right specialty. For severe trauma, go to emergency care immediately."

    return (
        "AI is temporarily limited, but I can still help. "
        "Share your city, symptoms/procedure, and budget range, and I will suggest how to shortlist hospitals in HealDeal."
    )


def _messages_to_hf_chat_messages(system_prompt: str, messages: list[dict], max_turns: int = 10) -> list[dict]:
    """Convert chat history to OpenAI-compatible chat message format."""
    trimmed = messages[-max_turns:]
    chat_messages = [{"role": "system", "content": system_prompt.strip()}]
    for msg in trimmed:
        role = "assistant" if msg.get("role") == "assistant" else "user"
        text = str(msg.get("content", "")).strip()
        if text:
            chat_messages.append({"role": role, "content": text})
    return chat_messages


def _try_huggingface_reply(system_prompt: str, messages: list[dict]) -> tuple[str | None, str | None]:
    """Try Hugging Face Inference API as fallback provider."""
    if not Settings.HF_API_KEY:
        return None, "HF_API_KEY not configured."

    chat_messages = _messages_to_hf_chat_messages(system_prompt, messages)
    endpoint = "https://router.huggingface.co/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {Settings.HF_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": Settings.HF_MODEL,
        "messages": chat_messages,
        "max_tokens": 320,
        "temperature": 0.4,
    }

    try:
        resp = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=Settings.CHAT_TIMEOUT_SECONDS,
        )
        if resp.status_code >= 400:
            return None, f"Hugging Face API error ({resp.status_code}): {resp.text}"

        data = resp.json()
        text = ""
        if isinstance(data, dict):
            choices = data.get("choices", [])
            if choices:
                text = str(choices[0].get("message", {}).get("content", "")).strip()

        if not text:
            return None, "Hugging Face returned empty output."

        return text, None
    except Exception as ex:
        return None, f"Hugging Face request failed: {ex}"


# ─────────────────────────────────────────────────────────
#  AI CHATBOT ROUTE
# ─────────────────────────────────────────────────────────
@app.route("/api/chat", methods=["POST"])
def api_chat():
    body    = request.json or {}
    messages = body.get("messages", [])
    api_key  = Settings.GEMINI_API_KEY

    system_prompt = """You are HealBot, an expert AI healthcare assistant embedded in HealDeal — 
an AI-powered hospital cost optimizer for India.

You help users:
1. Understand Cost-Effectiveness Score (CES) — a weighted score of cost, rating, distance, and sentiment
2. Choose the right hospital specialty for their condition
3. Understand treatment costs in India (give realistic INR ranges)
4. Navigate health insurance (CGHS, ESIC, Ayushman Bharat, Star Health, etc.)
5. Prepare questions to ask hospitals
6. Understand medical procedures in simple language

Guidelines:
- Always respond in simple, empathetic language
- Give SPECIFIC cost ranges in INR when asked
- Recommend consulting a doctor for medical decisions
- Be concise: 2-4 sentences per point
- For emergencies, always recommend calling 108 (India emergency)
- When unsure, say so — never fabricate medical facts

Current context: User is using HealDeal in India."""

    # Gemini expects "role" + "parts" message format.
    contents = []
    latest_user_text = ""
    for item in messages:
        role = item.get("role", "user")
        gemini_role = "model" if role == "assistant" else "user"
        text = str(item.get("content", "")).strip()
        if text:
            contents.append({"role": gemini_role, "parts": [{"text": text}]})
            if role == "user":
                latest_user_text = text

    if not contents:
        return _err("At least one chat message is required.", 400)

    if not api_key:
        hf_reply, hf_reason = _try_huggingface_reply(system_prompt, messages)
        if hf_reply:
            return _ok({
                "reply": hf_reply,
                "model": Settings.HF_MODEL,
                "provider": "huggingface",
                "fallback": True,
                "reason": "Gemini API key missing; used Hugging Face fallback.",
            })
        return _ok({
            "reply": _offline_healbot_reply(latest_user_text),
            "model": "fallback-offline",
            "fallback": True,
            "reason": f"Gemini API key missing. {hf_reason or ''}".strip(),
        })

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {
            "temperature": 0.4,
            "maxOutputTokens": 700,
        },
    }

    requested_model = body.get("model", Settings.GEMINI_MODEL)
    resolved_model = _resolve_gemini_model(api_key, requested_model)

    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{resolved_model}:generateContent?key={api_key}"
    )

    try:
        resp = requests.post(
            endpoint,
            json=payload,
            timeout=Settings.CHAT_TIMEOUT_SECONDS,
        )
        if resp.status_code == 404:
            # Retry once using fresh auto-resolution in case configured model is stale.
            fallback_model = _resolve_gemini_model(api_key, "")
            if fallback_model != resolved_model:
                endpoint = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{fallback_model}:generateContent?key={api_key}"
                )
                resp = requests.post(
                    endpoint,
                    json=payload,
                    timeout=Settings.CHAT_TIMEOUT_SECONDS,
                )
                resolved_model = fallback_model

        if resp.status_code >= 400:
            hf_reply, hf_reason = _try_huggingface_reply(system_prompt, messages)
            if hf_reply:
                return _ok({
                    "reply": hf_reply,
                    "model": Settings.HF_MODEL,
                    "provider": "huggingface",
                    "fallback": True,
                    "reason": _format_gemini_error(resp, resolved_model),
                })
            return _ok({
                "reply": _offline_healbot_reply(latest_user_text),
                "model": "fallback-offline",
                "fallback": True,
                "reason": f"{_format_gemini_error(resp, resolved_model)} | {hf_reason or 'HF unavailable.'}",
            })

        data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            hf_reply, hf_reason = _try_huggingface_reply(system_prompt, messages)
            if hf_reply:
                return _ok({
                    "reply": hf_reply,
                    "model": Settings.HF_MODEL,
                    "provider": "huggingface",
                    "fallback": True,
                    "reason": "Gemini returned no response candidates.",
                })
            return _ok({
                "reply": _offline_healbot_reply(latest_user_text),
                "model": "fallback-offline",
                "fallback": True,
                "reason": f"Gemini returned no response candidates. {hf_reason or ''}".strip(),
            })

        parts = candidates[0].get("content", {}).get("parts", [])
        reply = "\n".join(p.get("text", "") for p in parts).strip()
        if not reply:
            hf_reply, hf_reason = _try_huggingface_reply(system_prompt, messages)
            if hf_reply:
                return _ok({
                    "reply": hf_reply,
                    "model": Settings.HF_MODEL,
                    "provider": "huggingface",
                    "fallback": True,
                    "reason": "Gemini returned an empty response.",
                })
            return _ok({
                "reply": _offline_healbot_reply(latest_user_text),
                "model": "fallback-offline",
                "fallback": True,
                "reason": f"Gemini returned an empty response. {hf_reason or ''}".strip(),
            })
        return _ok({"reply": reply, "model": resolved_model})
    except Exception as e:
        hf_reply, hf_reason = _try_huggingface_reply(system_prompt, messages)
        if hf_reply:
            return _ok({
                "reply": hf_reply,
                "model": Settings.HF_MODEL,
                "provider": "huggingface",
                "fallback": True,
                "reason": str(e),
            })
        return _ok({
            "reply": _offline_healbot_reply(latest_user_text),
            "model": "fallback-offline",
            "fallback": True,
            "reason": f"{e} | {hf_reason or 'HF unavailable.'}",
        })


# ─────────────────────────────────────────────────────────
#  Serve Frontend
# ─────────────────────────────────────────────────────────
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_frontend(path):
    if path and (ROOT / "frontend" / path).exists():
        return send_from_directory(str(ROOT / "frontend"), path)
    return send_from_directory(str(ROOT / "frontend"), "index.html")


# ─────────────────────────────────────────────────────────
#  Entrypoint
# ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("🏥 HealDeal Backend starting...")
    print(f"   Dataset: {len(_df())} hospitals" if not _df().empty else "   ⚠️  Run data/generate_dataset.py first")
    print(f"   URL: http://localhost:{Settings.PORT}")
    print(f"   Chat model: {Settings.GEMINI_MODEL}")
    app.run(debug=Settings.DEBUG, port=Settings.PORT, host=Settings.HOST)
