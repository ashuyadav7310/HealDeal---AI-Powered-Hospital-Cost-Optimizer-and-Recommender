# HealDeal v2.0
AI-powered healthcare cost optimizer and hospital discovery tool.

## What This Project Includes
- Flask backend API (`backend/app.py`)
- Single-page frontend (`frontend/index.html`)
- ML modules for cost prediction, sentiment analysis, and CES ranking
- File-based user/auth storage (JSON), no SQL database by default

## Runtime Stack
- Python 3.10+
- Flask + Flask-CORS
- scikit-learn + pandas + numpy
- VADER sentiment
- Gemini API for chatbot responses

## Project Structure
```text
healdeal/
	backend/
		__init__.py
		app.py
		config.py
	frontend/
		index.html
	ml/
		ces_engine.py
		cost_model.py
		sentiment.py
	utils/
		auth.py
		geocoder.py
	data/
		hospitals.csv
		generate_dataset.py
		users.json               # created automatically on first registration
		geocode_cache.json       # created automatically on geocode calls
	models/
		*.pkl                    # trained model artifacts
	.env
	.env.example
	wsgi.py
	requirements.txt
```

## Environment Setup
Create `.env` in project root (already added):

```env
FLASK_ENV=development
FLASK_DEBUG=true
HOST=0.0.0.0
PORT=5000
SECRET_KEY=change-this-to-a-long-random-secret
CORS_ORIGINS=*
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-2.0-flash-lite
HF_API_KEY=your_huggingface_token_here
HF_MODEL=Qwen/Qwen2.5-7B-Instruct
CHAT_TIMEOUT_SECONDS=30
```

Default lightweight Gemini model is `gemini-2.0-flash-lite`.
Recommended low-cost Hugging Face fallback model is `Qwen/Qwen2.5-7B-Instruct`.

## Quick Start
```bash
# 1) Install dependencies
pip install -r requirements.txt

# 2) Generate dataset (if missing)
python data/generate_dataset.py

# 3) (Optional) pre-train cost model
python ml/cost_model.py

# 4) Run backend (serves API + frontend)
python backend/app.py

# 5) Open app
http://localhost:5000
```

## API Health Check
`GET /api/health`

## Production Entry
Use `wsgi.py` as the WSGI app module for production process managers.

## Chatbot Notes
- Backend chat endpoint: `POST /api/chat`
- Uses only server-side Gemini API key from `.env` (`GEMINI_API_KEY`)
- End users are not asked to provide any API key in the UI
- If Gemini is unavailable, backend tries Hugging Face (`HF_API_KEY`, `HF_MODEL`) before offline fallback

## Database Clarification
No relational/NoSQL database is configured by default.

Current persistence is file-based:
- `data/users.json`: users, XP, favorites, history
- `data/geocode_cache.json`: geocoder cache
- `data/hospitals.csv`: hospital dataset

For real-world deployment, replace file storage with PostgreSQL/MySQL and proper session/auth storage.

## Real-World Readiness Checklist
- Set `FLASK_ENV=production`
- Set `FLASK_DEBUG=false`
- Set strong `SECRET_KEY`
- Restrict `CORS_ORIGINS` to your frontend domain
- Move from JSON file auth storage to a real database
- Add automated tests and CI pipeline
- Run behind production WSGI server/reverse proxy
