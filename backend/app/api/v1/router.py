from fastapi import APIRouter

from app.api.v1.endpoints import data_sources, health, queries

api_router = APIRouter()

api_router.include_router(health.router)
api_router.include_router(queries.router)
api_router.include_router(data_sources.router)
