"""Classify source authentication challenges without attempting to bypass them."""
import re

def authentication_required(error):
    s=str(error).lower().replace("’", "'")
    return bool(re.search(r"sign in to confirm (?:you(?:'re| are) not a bot|your age)|login required|authentication required|sign in to confirm your identity", s))
