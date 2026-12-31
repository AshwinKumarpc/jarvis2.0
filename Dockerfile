FROM python:3.12-slim
WORKDIR /app
COPY hub_server.py .
ENV PORT=8787
EXPOSE 8787
# Set JARVIS_HUB_AUTH (from `python hub_server.py --init`) as an environment variable on your host.
CMD ["python", "hub_server.py"]
