import time
import json

from monitor.cpu import get_cpu, get_memory
from monitor.service import check_service
from monitor.alert import get_alert
from monitor.logger import log_data
from monitor.dashboard import generate_table
from rich.live import Live
# Load config
with open("config.json") as f:
    config = json.load(f)

url = config["url"]
cpu_threshold = config["cpu_threshold"]
interval = config["interval"]
retries = config.get("retries", 3)

with Live(refresh_per_second=1) as live:
    while True:
        cpu = get_cpu()
        memory = get_memory()
        status = check_service(url, retries)

        level, message = get_alert(cpu, status, cpu_threshold)

        table = generate_table(cpu, memory, status, level, message)
        live.update(table)

        log_entry = {
            "timestamp": time.ctime(),
            "cpu": cpu,
            "memory": memory,
            "status": status,
            "level": level,
            "message": message
        }

        log_data(log_entry)

        time.sleep(interval)