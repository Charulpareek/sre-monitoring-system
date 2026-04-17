# SRE Monitoring and Alerting System

## 📌 Overview
This project is a Designed to simulate production-grade Site Reliability Engineering (SRE) practices including monitoring, observability, and fault tolerance. It continuously monitors system metrics such as CPU and memory usage, performs service health checks, and provides real-time alerts through a CLI dashboard.

The system is designed with a modular architecture and is containerized using Docker to ensure consistent execution across environments.

---

## ✨ Features

- Real-time CPU and memory monitoring  
- Service health checks with retry logic  
- Alerting system (INFO / WARNING / CRITICAL)  
- Structured logging for observability  
- Modular architecture for maintainability  
- Real-time CLI dashboard using Rich  
- Dockerized deployment
- Real-time system observability with live dashboard updates

---

## 🧩 System Design

The system follows a modular architecture:

- **Monitoring Layer** → Collects CPU, memory, and service health metrics  
- **Alerting Layer** → Determines system state based on thresholds  
- **Logging Layer** → Structured logs are stored in JSON format to enable observability and easier debugging in production-like environments.
- **Visualization Layer** → Displays real-time data using a CLI dashboard  

---
## ⚙️ Configuration

The system uses a `config.json` file to configure:
- Target service URL
- CPU threshold
- Monitoring interval
- Retry attempts
## 📊 Output

### 🔹 Real-Time Dashboard
![Dashboard](images/dashboard.png)

Displays live CPU usage, memory usage, service status, and alert levels.

---

### 🔹 Docker Execution
![Docker Dashboard](images/docker-dashboard.png)

Shows the application running inside a Docker container.

---

### 🔹 Docker Container Monitoring
![Docker Desktop](images/docker-desktop.png)

Docker Desktop view showing container resource usage.

---

### 🔹 Structured Logs
![Logs](images/logs.png)

Logs are stored in JSON format for observability and debugging.

---

## 🚀 Getting Started

### 🔹 Run Locally

```bash
pip install psutil requests rich
python main.py
```
### 🔹 Run with Docker
```bash
docker build -t sre-monitor .
docker run -it sre-monitor
```
## 🧠 Key Concepts Demonstrated

- Monitoring and observability  
- Fault tolerance using retry logic  
- Incident detection and alerting  
- Modular system design  
- Containerization using Docker  

---
## 📂 Project Structure
```
sre-monitor/
│
├── monitor/
│ ├── init.py
│ ├── cpu.py
│ ├── service.py
│ ├── alert.py
│ ├── logger.py
│ └── dashboard.py
│
├── images/
│ ├── dashboard.png
│ ├── docker-dashboard.png
│ ├── docker-desktop.png
│ └── logs.png
│
├── main.py
├── config.json
├── Dockerfile
├── .gitignore
└── README.md
```
---
## 🔮 Future Improvements

- Email or Slack alert integration  
- Web-based dashboard (UI)  
- Prometheus & Grafana integration  
- Distributed monitoring support  

---
## 📌 Conclusion
This project demonstrates practical implementation of SRE principles including monitoring, reliability, observability, and deployment. It reflects real-world engineering practices and is suitable for backend and Site Reliability Engineering roles.
