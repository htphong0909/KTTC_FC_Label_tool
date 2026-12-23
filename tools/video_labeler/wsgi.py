"""WSGI entry point for running KTTC_FC Video Labeler behind Gunicorn on Linux."""

from tools.video_labeler.app import create_app

app = create_app()
