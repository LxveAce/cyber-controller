"""Serve two isolated profiles to the offline Preferences browser test."""

import json
import os
import sys
from pathlib import Path

from tests.workspace.test_wire_appearance import profiles

if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with profiles(root) as (_, users):
        for line in sys.stdin:
            item = json.loads(line)
            client, _ = users[item.pop("profile")]
            with client.open(**item) as response:
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                print(json.dumps(reply), flush=True)
