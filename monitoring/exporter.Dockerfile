# netlab exporter image. It reaches lab containers through the Docker socket
# (docker exec), never through the lab data plane.
FROM docker:28-cli AS dockercli

FROM python:3.12-slim
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY netlab/ netlab/
COPY templates/ templates/
COPY inventory/ inventory/
EXPOSE 9108
ENTRYPOINT ["python", "-m", "netlab.exporter"]
CMD ["--inventory", "inventory/bgp.yml", "--port", "9108", "--interval", "5"]
