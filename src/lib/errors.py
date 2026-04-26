class AppError(Exception):
    status: int = 500
    code: str = "INTERNAL_ERROR"

class Unauthorized(AppError):
    status = 401
    code = "UNAUTHORIZED"

class Forbidden(AppError):
    status = 403
    code = "FORBIDDEN"

class NotFound(AppError):
    status = 404
    code = "NOT FOUND"

class InvalidInput(AppError):
    status = 400
    code = "INVALID INPUT"

class Conflict(AppError):
    status = 409
    code = "CONFLICT"


