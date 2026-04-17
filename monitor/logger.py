import json

def log_data(data):
    with open("logs.txt", "a") as f:
        f.write(json.dumps(data) + "\n")