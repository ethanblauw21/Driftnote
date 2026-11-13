import os

os.environ["RELATE_TELEMETRY"] = "0"
os.environ["DO_NOT_TRACK"] = "1"
# Never let a test read or write the developer's real machine store (~/.relatehack/user.rl).
os.environ["RELATEHACK_USER_STORE"] = "off"
