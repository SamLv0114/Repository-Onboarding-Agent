import os

# API tests exercise the offline demo engine; agent-engine tests opt in
# explicitly with fake models, so the suite never calls OpenAI.
#
# Set these before any app module is imported: app.services.qa loads
# backend/.env, and load_dotenv never overrides a variable that already
# exists, so a developer's local .env (e.g. QA_SUFFICIENCY_MODE=llm or
# LangSmith tracing) can't turn tests into real model calls or upload traces.
os.environ["QA_ENGINE"] = "demo"
os.environ["QA_SUFFICIENCY_MODE"] = "keyword"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
