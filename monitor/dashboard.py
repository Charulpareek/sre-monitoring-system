from rich.console import Console
from rich.table import Table

console = Console()

def generate_table(cpu, memory, status, level, message):
    table = Table(title="SRE Monitoring Dashboard")

    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("CPU Usage", f"{cpu}%")
    table.add_row("Memory Usage", f"{memory}%")
    table.add_row("Service Status", str(status))
    table.add_row("Alert Level", level)
    table.add_row("Message", message)

    return table