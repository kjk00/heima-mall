"""Unit tests run hermetically: external services are disabled by default.

app.config.load_environment() exports .env values via os.environ.setdefault, so a
test that builds a default app would otherwise leak local MongoDB/MinIO/ES/Redis
settings into every later test. Neutralize them here; gated integration tests
re-enable specific services inside unittest.mock.patch.dict(os.environ, ...).
"""
import os
from pathlib import Path
import tempfile

for _key in ('REDIS_URL', 'ELASTICSEARCH_URL', 'RABBITMQ_URL', 'MONGODB_URL', 'OSS_ENDPOINT', 'PHOTO_SEARCH_API_KEY'):
    os.environ[_key] = ''

# Never read or update the shop's real image index from a test application.
# Tests that need a built index provide their own path inside patch.dict.
_visual_search_directory = tempfile.TemporaryDirectory(prefix='heima-tests-visual-')
os.environ['VISUAL_SEARCH_INDEX_PATH'] = str(
    Path(_visual_search_directory.name) / 'unbuilt-index')
