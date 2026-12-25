terraform {
  required_version = ">= 1.12.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # The bucket's name holds the account number, so it is passed in by scripts/cloud.sh.
  backend "s3" {
    key          = "site.tfstate"
    use_lockfile = true
  }

  # Encrypted on this machine, before anything is uploaded. Without the key nothing is written at all.
  encryption {
    key_provider "aws_kms" "state" {
      kms_key_id = var.state_key
      key_spec   = "AES_256"
      region     = var.region
    }
    method "aes_gcm" "default" {
      keys = key_provider.aws_kms.state
    }
    state {
      method   = method.aes_gcm.default
      enforced = true
    }
    plan {
      method   = method.aes_gcm.default
      enforced = true
    }
  }
}
