from tomato_common.service import create_service

app = create_service("control-plane", health_path="/api/health", postgres_pool_size=5)
