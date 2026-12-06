"""Source URLs and fixed settings."""

DATASET_ID = "43nn-pn8j"
DOMAIN = "https://data.cityofnewyork.us"

# SODA3 export: the whole dataset as CSV in one request, no app token needed.
# The older /api/views/{id}/rows.csv endpoint was deprecated in October 2026 (sunset 16-22 Dec 2026).
EXPORT_URL = f"{DOMAIN}/api/v3/views/{DATASET_ID}/export.csv"
METADATA_URL = f"{DOMAIN}/api/views/{DATASET_ID}.json"
COUNT_URL = f"{DOMAIN}/resource/{DATASET_ID}.json?$select=count(*)"

USER_AGENT = "nyc-eat-safe-archive/1.0"

# Response headers worth keeping as evidence of what the server said.
KEPT_HEADERS = (
    "Content-Type", "Content-Disposition", "Content-Length", "ETag", "Last-Modified", "Date",
    "Deprecation", "Sunset", "X-SODA2-Data-Out-Of-Date", "X-SODA2-Truth-Last-Modified",
    "X-SODA2-Fields", "X-SODA2-Types",
)

STORAGE_CLASS = "GLACIER_IR"
MANIFEST_SCHEMA = 1

# Flags, never rejections: a day outside these bounds is stored and an alert is raised.
SIZE_OUTLIER_RATIO = 0.20  # raw size differs from the previous run by more than 20%
