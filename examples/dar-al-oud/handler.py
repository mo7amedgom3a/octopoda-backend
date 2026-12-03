"""AWS Lambda entry point for the unchanged Dar Al-Oud Flask app.

Package ``app.py``, ``templates/``, ``static/``, this file and its dependencies into
``dar-al-oud.zip``. Product photos are **not** in the zip; they live in the public S3 bucket and
are addressed through ``IMAGE_BASE_URL``.
"""

from mangum import Mangum

from app import app

handler = Mangum(app)
