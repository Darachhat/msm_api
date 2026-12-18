from datetime import date
from typing   import List, Optional
from uuid     import UUID

from fastapi        import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps.auth_deps          import get_current_user, require_permission, require_resource_permission, require_roles
from app.core.db                     import getSession
from app.core.enum                   import PERMISSION_ACTION_ENUM, ROLE_CODE_ENUM, SERVICE_MODULE_ENUM, is_admin_role
from app.models.data_model           import USER_MODEL
from app.schemas.base_schema         import IResponseBase
from app.schemas.dispensing_schema   import (
    AutoAssignConfirmRequest
    , DispensingCreate
    , DispensingItemUpdate
    , DispensingLineResponse
    , DispensingResponse
    , DispensingUpdate
    , DispensingVisitCreate
    , DoctorResponse
    , PaymentMethodResponse
    , ShiftResponse
)
from app.services.dispensing_service import DispensingService
from app.services.permission_service import PermissionService

router = APIRouter()


@router.get(
    "/shifts"
    , response_model = IResponseBase[List[ShiftResponse]]
    , summary        = "List active shifts"
)
def list_shifts(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(get_current_user)
):
    rows = DispensingService.list_shifts(session)
    return IResponseBase(data = [ShiftResponse.model_validate(r) for r in rows])


@router.get(
    "/payment-methods"
    , response_model = IResponseBase[List[PaymentMethodResponse]]
    , summary        = "List active payment methods"
)
def list_payment_methods(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(get_current_user)
):
    rows = DispensingService.list_payment_methods(session)
    return IResponseBase(data = [PaymentMethodResponse.model_validate(r) for r in rows])


@router.get(
    "/doctors"
    , response_model = IResponseBase[List[DoctorResponse]]
    , summary        = "List active doctors"
)
def list_doctors(
    session        : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(get_current_user)
):
    rows = DispensingService.list_doctors(session)
    return IResponseBase(data = [DoctorResponse.model_validate(r) for r in rows])


@router.get(
    "/items"
    , response_model = IResponseBase[List[DispensingLineResponse]]
    , summary        = "List individual dispensing lines (usage history)"
)
def list_dispensing_items(
    start_date        : Optional[date] = Query(None)
    , end_date        : Optional[date] = Query(None)
    , patient_id      : Optional[UUID] = Query(None)
    , medicine_id     : Optional[UUID] = Query(None)
    , tabs            : Optional[str]  = Query(None, description = "Comma-separated: TABLET,INJECTION,NARCOTIC")
    , payment_code    : Optional[str]  = Query(None, description = "CASH | NSSF | HEF | CREDIT | VULNERABLE")
    , shift_code      : Optional[str]  = Query(None, description = "MORNING | AFTERNOON | NIGHT")
    , department_code : Optional[str]  = Query(None)
    , limit           : int            = Query(50, ge = 1, le = 2000)
    , offset          : int            = Query(0, ge = 0)
    , session         : Session        = Depends(getSession)
    , current_user    : USER_MODEL     = Depends(
        require_resource_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    effective_dept = department_code or (
        None if is_admin_role(current_user.role_code) else current_user.department_code
    )
    rows, total = DispensingService.list_items(
        session           = session
        , start_date      = start_date
        , end_date        = end_date
        , patient_id      = patient_id
        , medicine_id     = medicine_id
        , tabs            = tabs
        , payment_code    = payment_code
        , shift_code      = shift_code
        , department_code = effective_dept
        , limit           = limit
        , offset          = offset
    )
    return IResponseBase(data = rows, total = total)


@router.post(
    "/visit"
    , response_model = IResponseBase[DispensingResponse]
    , summary        = "Record patient medicine usage visit atomically with FEFO batch deduction"
)
def record_dispensing_visit(
    payload        : DispensingVisitCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.WRITE)
    )
):
    PermissionService.enforce_department_scope(current_user, payload.department_code)
    res = DispensingService.record_visit(session, payload, current_user.username)
    return IResponseBase(
        data      = res
        , message = "Usage recorded"
    )


@router.put(
    "/items/{item_id}"
    , response_model = IResponseBase[DispensingLineResponse]
    , summary        = "Update dispensing line item quantity (adjusting stock) and confirm auto-assigned record"
)
def update_dispensing_item(
    item_id        : UUID
    , payload      : DispensingItemUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    updated = DispensingService.update_item(session, item_id, payload, current_user.username)
    return IResponseBase(data = updated, message = "Dispensing line item updated")


@router.get(
    "/auto-assign/status"
    , response_model = IResponseBase[dict]
    , summary        = "Check unconfirmed auto-assigned usage records for today"
)
def auto_assign_status(
    target_date     : Optional[date] = Query(None)
    , department_code : Optional[str] = Query(None)
    , session       : Session        = Depends(getSession)
    , current_user  : USER_MODEL     = Depends(
        require_resource_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    effective_dept = department_code or (None if is_admin_role(current_user.role_code) else current_user.department_code)
    return IResponseBase(data = DispensingService.auto_assign_status(session, target_date, effective_dept))


@router.post(
    "/auto-assign"
    , response_model = IResponseBase[dict]
    , summary        = "Auto-assign yesterday's usage for active non-discharged patients on a new day"
)
def auto_assign_daily_usage(
    target_date     : Optional[date] = Query(None)
    , department_code : Optional[str] = Query(None)
    , session       : Session        = Depends(getSession)
    , current_user  : USER_MODEL     = Depends(require_roles([ROLE_CODE_ENUM.SUPER_ADMIN.value]))
):
    effective_dept = department_code or (None if is_admin_role(current_user.role_code) else current_user.department_code)
    res = DispensingService.auto_assign_daily_usage(
        session
        , current_user.username
        , target_date
        , effective_dept
        , force = True
    )
    return IResponseBase(data = res, message = "Auto-assign completed")


@router.post(
    "/auto-assign/confirm"
    , response_model = IResponseBase[dict]
    , summary        = "Confirm auto-assigned usage records (unchanged)"
)
def confirm_auto_assigned(
    payload        : AutoAssignConfirmRequest
    , department_code : Optional[str] = Query(None)
    , session      : Session        = Depends(getSession)
    , current_user : USER_MODEL     = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    effective_dept = department_code or (None if is_admin_role(current_user.role_code) else current_user.department_code)
    res = DispensingService.confirm_auto_assigned(
        session
        , username        = current_user.username
        , dispensing_ids  = payload.dispensing_ids
        , confirm_all     = payload.confirm_all
        , target_date     = payload.target_date
        , department_code = effective_dept
    )
    return IResponseBase(data = res, message = "Auto-assigned usage confirmed")


@router.delete(
    "/items/{item_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete one dispensing line item and restore stock batches"
)
def delete_dispensing_item(
    item_id        : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.DELETE)
    )
):
    DispensingService.delete_item(session, item_id, current_user.username)
    return IResponseBase(
        data      = {"id": str(item_id)}
        , message = "Dispensing line deleted"
    )


@router.post(
    ""
    , response_model = IResponseBase[DispensingResponse]
    , summary        = "Create patient dispensing record"
)
def create_dispensing(
    payload        : DispensingCreate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.WRITE)
    )
):
    PermissionService.enforce_department_scope(current_user, payload.department_code)
    res = DispensingService.create_dispensing(session, payload, current_user.username)
    return IResponseBase(
        data      = res
        , message = "Dispensing record created"
    )


@router.get(
    ""
    , response_model = IResponseBase[List[DispensingResponse]]
    , summary        = "List patient dispensing records"
)
def list_dispensing(
    start_date        : Optional[date] = Query(None)
    , end_date        : Optional[date] = Query(None)
    , patient_id      : Optional[UUID] = Query(None)
    , medicine_id     : Optional[UUID] = Query(None)
    , tabs            : Optional[str]  = Query(None, description = "Comma-separated: TABLET,INJECTION,NARCOTIC")
    , category_code   : Optional[str]  = Query(None)
    , payment_code    : Optional[str]  = Query(None)
    , shift_code      : Optional[str]  = Query(None)
    , department_code : Optional[str]  = Query(None)
    , limit           : int            = Query(50, ge = 1, le = 500)
    , offset          : int            = Query(0, ge = 0)
    , session         : Session        = Depends(getSession)
    , current_user    : USER_MODEL     = Depends(
        require_resource_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    effective_dept = department_code or (
        None if is_admin_role(current_user.role_code) else current_user.department_code
    )
    rows, total = DispensingService.list_dispensing(
        session           = session
        , start_date      = start_date
        , end_date        = end_date
        , patient_id      = patient_id
        , medicine_id     = medicine_id
        , tabs            = tabs
        , category_code   = category_code
        , payment_code    = payment_code
        , shift_code      = shift_code
        , department_code = effective_dept
        , limit           = limit
        , offset          = offset
    )
    return IResponseBase(data = rows, total = total)


@router.get(
    "/{dispensing_id}"
    , response_model = IResponseBase[DispensingResponse]
    , summary        = "Get dispensing record"
)
def get_dispensing(
    dispensing_id  : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.READ)
    )
):
    res = DispensingService.get_dispensing(session, dispensing_id)
    PermissionService.enforce_department_scope(current_user, res.department_code)
    return IResponseBase(data = res)


@router.put(
    "/{dispensing_id}"
    , response_model = IResponseBase[DispensingResponse]
    , summary        = "Update dispensing record"
)
def update_dispensing(
    dispensing_id  : UUID
    , payload      : DispensingUpdate
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.UPDATE)
    )
):
    existing = DispensingService.get_dispensing(session, dispensing_id)
    PermissionService.enforce_department_scope(current_user, existing.department_code)
    res = DispensingService.update_dispensing(session, dispensing_id, payload, current_user.username)
    return IResponseBase(
        data      = res
        , message = "Dispensing record updated"
    )


@router.delete(
    "/{dispensing_id}"
    , response_model = IResponseBase[dict]
    , summary        = "Delete dispensing record"
)
def delete_dispensing(
    dispensing_id  : UUID
    , session      : Session    = Depends(getSession)
    , current_user : USER_MODEL = Depends(
        require_permission(SERVICE_MODULE_ENUM.DISPENSING.value, PERMISSION_ACTION_ENUM.DELETE)
    )
):
    existing = DispensingService.get_dispensing(session, dispensing_id)
    PermissionService.enforce_department_scope(current_user, existing.department_code)
    DispensingService.delete_dispensing(session, dispensing_id, current_user.username)
    return IResponseBase(
        data      = {"id": str(dispensing_id)}
        , message = "Dispensing record deleted"
    )
