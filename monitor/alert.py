def get_alert(cpu, status, cpu_threshold):
    if status == 200 and cpu <= cpu_threshold:
        return "INFO", "System Healthy"
    elif cpu > cpu_threshold:
        return "WARNING", "High CPU Usage"
    else:
        return "CRITICAL", "Service Down"