import os
import tempfile

# Separate database for tests, set before adsagent is imported.
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/test.db"
os.environ["SLACK_BOT_TOKEN"] = ""
