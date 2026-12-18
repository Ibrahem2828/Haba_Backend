from rest_framework.views import exception_handler
from rest_framework.exceptions import APIException
from uuid import uuid4

class ConflictError(APIException):
    status_code=409

def handle(exc,context):
    response=exception_handler(exc,context)
    if response is not None:
        status=response.status_code
        code=str(exc.detail) if isinstance(exc,ConflictError) else {400:'INVALID',403:'DENIED',401:'AUTH',404:'MISSING',429:'RATE_LIMIT'}.get(status,'ERROR')
        response.data={'code':code,'requestId':str(uuid4()),'fieldErrors':response.data if status==400 else {}}
        if context['request'].path.startswith('/api/v1/'):
            response.data={'code':code,'message':code,'request_id':str(uuid4())}
        if status==400:
            response.status_code=422
    return response
