import os

# Folder meta_upload_ad_image may read local image files from.
ALLOWED_IMAGE_DIR = os.path.realpath(os.environ.get("ALLOWED_IMAGE_DIR", "/tmp/ad_images"))
