"""制度文档导入与管理的业务错误，错误码集中在此。解析本身的错误见 app.rag.parsing.errors。"""

from app.core.exceptions import AppException


def document_not_found() -> AppException:
    return AppException(
        code="DOCUMENT_NOT_FOUND", message="制度不存在", status_code=404
    )


def version_not_found() -> AppException:
    return AppException(
        code="VERSION_NOT_FOUND", message="文档版本不存在", status_code=404
    )


def chunk_not_found() -> AppException:
    return AppException(code="CHUNK_NOT_FOUND", message="切片不存在", status_code=404)


def relation_not_found() -> AppException:
    return AppException(
        code="RELATION_NOT_FOUND", message="制度关系不存在", status_code=404
    )


def relation_exists() -> AppException:
    return AppException(
        code="RELATION_EXISTS",
        message="这两部制度之间已有关系，请直接修改它",
        status_code=409,
    )


def relation_invalid(message: str) -> AppException:
    return AppException(code="RELATION_INVALID", message=message, status_code=422)


def relation_source_unpublished() -> AppException:
    return AppException(
        code="RELATION_SOURCE_NOT_PUBLISHED",
        message="来源制度没有已发布的版本，关系不会对用户显示",
        status_code=409,
    )


def relation_not_deletable() -> AppException:
    return AppException(
        code="RELATION_NOT_DELETABLE",
        message="只能删除手工添加的关系；自动识别的关系请驳回",
        status_code=409,
    )


def job_not_found() -> AppException:
    return AppException(
        code="IMPORT_JOB_NOT_FOUND", message="导入任务不存在", status_code=404
    )


def duplicate_version() -> AppException:
    return AppException(
        code="DOCUMENT_VERSION_DUPLICATE",
        message="该制度已有相同文件的版本",
        status_code=409,
    )


def version_state_conflict(message: str) -> AppException:
    return AppException(code="VERSION_STATE_CONFLICT", message=message, status_code=409)


def import_in_progress(
    message: str = "该版本正在处理，请等待当前任务结束",
) -> AppException:
    return AppException(
        code="IMPORT_IN_PROGRESS",
        message=message,
        status_code=409,
    )


def job_not_retryable() -> AppException:
    return AppException(
        code="IMPORT_JOB_NOT_RETRYABLE", message="只能重试失败的任务", status_code=409
    )


def file_not_available() -> AppException:
    return AppException(
        code="FILE_NOT_AVAILABLE", message="该版本没有可预览的 PDF", status_code=404
    )
