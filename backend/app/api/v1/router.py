from fastapi import APIRouter

from app.api.v1.endpoints.admin import router as admin_router
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.chat import router as chat_router
from app.api.v1.endpoints.crawler_admin import router as crawler_admin_router
from app.api.v1.endpoints.documents import router as documents_router
from app.api.v1.endpoints.favorites import router as favorites_router
from app.api.v1.endpoints.graph import router as graph_router
from app.api.v1.endpoints.graph_admin import router as graph_admin_router
from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.imports import router as imports_router
from app.api.v1.endpoints.library import router as library_router
from app.api.v1.endpoints.search import router as search_router
from app.api.v1.endpoints.users import router as users_router
from app.api.v1.endpoints.versions import router as versions_router

api_router = APIRouter()

api_router.include_router(health_router, tags=["health"])

api_router.include_router(
    auth_router,
    prefix="/auth",
    tags=["auth"],
)

api_router.include_router(
    users_router,
    prefix="/users",
    tags=["users"],
)

api_router.include_router(search_router, prefix="/search", tags=["search"])
api_router.include_router(library_router, prefix="/library", tags=["library"])
api_router.include_router(graph_router, prefix="/graph", tags=["graph"])
api_router.include_router(chat_router, prefix="/chat", tags=["chat"])
api_router.include_router(favorites_router, prefix="/favorites", tags=["favorites"])

api_router.include_router(admin_router, prefix="/admin", tags=["admin"])
api_router.include_router(graph_admin_router, prefix="/admin/graph", tags=["graph"])
api_router.include_router(
    crawler_admin_router, prefix="/admin/crawler", tags=["crawler"]
)

api_router.include_router(
    documents_router, prefix="/admin/documents", tags=["documents"]
)

api_router.include_router(imports_router, prefix="/admin/imports", tags=["documents"])

api_router.include_router(versions_router, prefix="/admin/versions", tags=["documents"])
