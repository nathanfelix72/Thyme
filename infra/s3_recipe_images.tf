# Private storage for recipe photos users upload. The bucket is never public and has no
# presigned or CloudFront access: only the API role reads and writes it, and the API
# serves a photo only to the user who owns it (backend/app/modules/recipes/images_router.py).
# Objects are keyed "<user>/<recipe>/<version>/{display,thumb}.jpg".

resource "aws_s3_bucket" "recipe_images" {
  bucket = "${var.project_name}-recipe-images-${random_id.bucket_suffix.hex}"

  tags = {
    Project = var.project_name
    Purpose = "user-recipe-photos"
  }
}

resource "aws_s3_bucket_public_access_block" "recipe_images" {
  bucket = aws_s3_bucket.recipe_images.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "recipe_images" {
  bucket = aws_s3_bucket.recipe_images.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "recipe_images" {
  bucket = aws_s3_bucket.recipe_images.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "recipe_images" {
  bucket = aws_s3_bucket.recipe_images.id

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# Refuse any request that is not over TLS.
data "aws_iam_policy_document" "recipe_images_tls_only" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.recipe_images.arn, "${aws_s3_bucket.recipe_images.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "recipe_images" {
  bucket     = aws_s3_bucket.recipe_images.id
  policy     = data.aws_iam_policy_document.recipe_images_tls_only.json
  depends_on = [aws_s3_bucket_public_access_block.recipe_images]
}
