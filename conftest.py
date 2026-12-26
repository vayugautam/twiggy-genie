import os


os.environ["DATABASE_URL"] = "sqlite://"
os.environ["GROQ_API_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ.setdefault("TWIGGY_RUN_POSTGRES_TESTS", "0")
