"""OpsPilot v2: conversation inbox data model and FastAPI back end.

Version 1 (opspilot.server, opspilot.store) stays dependency-free and keeps working as a fallback.
Only opspilot.v2.app and opspilot.v2.__main__ import FastAPI; the store, seed and service here use
the standard library alone.
"""
