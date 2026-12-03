resource "aws_dynamodb_table" "user_secrets" {
  name         = "${var.project_name}-user-secrets"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"

  attribute {
    name = "user_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "BYOK-encrypted-provider-keys"
  }
}

# Ready for the recipes sprint — empty table, no write traffic yet.
resource "aws_dynamodb_table" "recipes" {
  name         = "${var.project_name}-recipes"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"
  range_key    = "recipe_id"

  attribute {
    name = "user_id"
    type = "S"
  }

  attribute {
    name = "recipe_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "standardized-recipe-json"
  }
}

# Per-user budget (amount + weekly/monthly period). One small item per user.
resource "aws_dynamodb_table" "budget_settings" {
  name         = "${var.project_name}-budget-settings"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"

  attribute {
    name = "user_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "per-user-budget-settings"
  }
}

# Per-user recipe marks: star rating, "I made this" history, private notes.
# One item per (user, recipe). recipe_ref = "<owner>#<recipe_id>" where owner is
# "me" (personal recipe) or "shared" (Thyme library), so ids never collide.
# The GSI lets us average community ratings for a shared recipe without a scan.
resource "aws_dynamodb_table" "recipe_marks" {
  name         = "${var.project_name}-recipe-marks"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"
  range_key    = "recipe_ref"

  attribute {
    name = "user_id"
    type = "S"
  }

  attribute {
    name = "recipe_ref"
    type = "S"
  }

  global_secondary_index {
    name            = "recipe_ref-index"
    hash_key        = "recipe_ref"
    projection_type = "INCLUDE"
    non_key_attributes = ["rating"]
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "per-user-recipe-marks"
  }
}

# Planning sessions: one item per approved meal plan (meals planned, seconds taken, estimated
# minutes saved) for the "time saved" stat. session_id is a client-made id, so a retry overwrites.
resource "aws_dynamodb_table" "planning_sessions" {
  name         = "${var.project_name}-planning-sessions"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"
  range_key    = "session_id"

  attribute {
    name = "user_id"
    type = "S"
  }

  attribute {
    name = "session_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "per-user-planning-sessions"
  }
}

# Public comments on Thyme library recipes. One item per comment: recipe_id (PK) plus a sort key
# "<created_at>#<comment_id>", so a recipe's comments come back newest first. The user_id + created_at index
# is how the per-user rate limit (3 a minute, 30 a day) counts recent comments without scanning. `reported_by`
# only exists on reported comments (the admin page reads those with a filtered scan: reports are rare).
resource "aws_dynamodb_table" "recipe_comments" {
  name         = "${var.project_name}-recipe-comments"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "recipe_id"
  range_key    = "sk"

  attribute {
    name = "recipe_id"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  attribute {
    name = "user_id"
    type = "S"
  }

  attribute {
    name = "created_at"
    type = "S"
  }

  global_secondary_index {
    name            = "user_id-created_at-index"
    hash_key        = "user_id"
    range_key       = "created_at"
    projection_type = "KEYS_ONLY"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "thyme-library-recipe-comments"
  }
}

# Per-user Google Drive link state for Smart import: a Drive-only refresh token (encrypted
# by the API with the same key as other user secrets) and a "stopped using Drive" flag.
# One small item per user.
resource "aws_dynamodb_table" "google_drive" {
  name         = "${var.project_name}-google-drive"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "user_id"

  attribute {
    name = "user_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Purpose = "per-user-google-drive-link"
  }
}
