"""Mint a join token for the local dev server (dev key pair; loopback only)."""
import sys
from livekit import api
room = sys.argv[1] if len(sys.argv) > 1 else "compare"
t = api.AccessToken("devkey", "secret").with_identity("caller").with_name("caller") \
    .with_grants(api.VideoGrants(room_join=True, room=room)).to_jwt()
print(t)
