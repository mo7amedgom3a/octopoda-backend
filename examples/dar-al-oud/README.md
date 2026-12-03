# `dar-al-oud` — the store on S3 + Lambda + Aurora

A simple AWS architecture for
[`AymanMahmoud33/dar-al-oud-store`](https://github.com/AymanMahmoud33/dar-al-oud-store): a public
S3 bucket for product photos, a Lambda backend behind HTTP API, and Aurora MySQL Serverless v2 for
the store database.

## What the repo needs

The store is a Flask + PyMySQL app. Keep it as-is; add a Lambda adapter instead of rewriting it:

```python
# handler.py — the only new file
from mangum import Mangum
from app import app

handler = Mangum(app)
```

- Add `mangum` to the deployment package (not necessarily to `requirements.txt`). The included
  [handler.py](handler.py) is the only new source file.
- Set `IMAGE_BASE_URL` to the public S3 bucket URL, for example
  `https://dar-al-oud-images.s3.amazonaws.com`.
- Set `DB_HOST` to the Aurora writer endpoint, `DB_NAME=store`, `DB_USER=store`, and
  `DB_PASSWORD` from the secret.
- Set a stable `SECRET_KEY`; without it carts are lost between Lambda instances.
- Load `store.sql` into Aurora once, then upload `images/` to the public bucket.

Package it with:

```bash
pip install -r requirements.txt mangum -t build/
cp app.py handler.py -t build/ && cp -r templates static build/
cd build && zip -r ../dar-al-oud.zip .
```

Upload the zip to the Lambda function the Terraform module creates.

## What the architecture provisions

- VPC, public subnet + NAT, two private subnets for Lambda and Aurora
- Public S3 bucket with a bucket policy for `s3:GetObject` and a public access block that allows it
- Lambda backend in the private subnet, HTTP API in front
- Aurora MySQL cluster (`aurora-mysql`, Serverless v2, 0.5–4 ACU) and one `db.serverless` instance
- DB subnet group across two AZs, security groups, KMS key, Secrets Manager secret, log group

## Region

The sample uses `me-central-1` availability zones (the store is in Madinah). Change the AZs and
the AMI if you deploy elsewhere. The public bucket URL is global.

## Trade-offs

The public bucket is only for product photos. Do **not** put order data or credentials there.
Aurora is private; the Lambda reaches it through the VPC. The Lambda also uses the NAT gateway for
S3/AWS API traffic. A production hardening pass would add an S3 gateway endpoint, a Lambda
concurrency limit, and an API Gateway usage plan.

## Validate it

```bash
uv run pytest -q tests/unit/test_reference_architectures.py::test_dar_al_oud_store_uses_public_s3_lambda_and_aurora
```

The test parses, compiles, exports and runs `terraform fmt`; with the pinned provider cache it also
runs `terraform init -backend=false` and `terraform validate`.
