from tomato_common.service import create_service

app = create_service("gateway", health_path="/healthz")
