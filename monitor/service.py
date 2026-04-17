import requests
import time

def check_service(url, retries):
    for _ in range(retries):
        try:
            r = requests.get(url, timeout=2)
            if r.status_code == 200:
                return 200
        except:
            time.sleep(1)
    return "DOWN"