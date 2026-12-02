ARG PRODUCTION_IMAGE
FROM ${PRODUCTION_IMAGE}
COPY trusted_fixture.py deny_network.py seed.bundle /opt/fixture/
ENTRYPOINT ["python3", "/opt/fixture/trusted_fixture.py"]
