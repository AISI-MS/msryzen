import json
import sys
req = json.load(sys.stdin)
if req["params"].get("broken"):
    sys.exit(1)
print(json.dumps({"argv": req["program"] + ["--config", "config.txt"], "files": {"config.txt": json.dumps(req["inputs"])}}))
