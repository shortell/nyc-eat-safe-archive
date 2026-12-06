# COMPLIANCE mode cannot be shortened or removed by anyone, including the AWS root user, for 10 years
# per object. Review `terraform plan` before applying.
environment     = "prod"
lock_mode       = "COMPLIANCE"
retention_years = 10
