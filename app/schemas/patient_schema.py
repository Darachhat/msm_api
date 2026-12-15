from datetime import date, datetime
from decimal  import Decimal
from typing   import List, Optional
from uuid     import UUID

from pydantic import BaseModel, ConfigDict, Field


from app.core.constants import utc_now_naive


class DischargeTypeResponse(BaseModel):
    id           : UUID
    code         : str
    name         : str
    name_kh      : str
    record_order : int = 0

    model_config = ConfigDict(from_attributes = True)


class PatientCreate(BaseModel):
    patient_code        : Optional[str]      = None
    bed_no              : Optional[str]      = Field(None, max_length = 50)
    full_name           : str                = Field(..., min_length = 1, max_length = 255)
    sex                 : Optional[str]      = None
    age                 : Optional[str]      = None
    diagnostic          : Optional[str]      = None
    pob_province        : Optional[str]      = None
    date_in             : datetime           = Field(default_factory = utc_now_naive)
    date_out            : Optional[datetime] = None
    discharge_type_code : Optional[str]      = Field(None, max_length = 50)
    note                : Optional[str]      = None


class PatientReadmit(BaseModel):
    date_in    : datetime      = Field(default_factory = utc_now_naive)
    bed_no     : Optional[str] = Field(None, max_length = 50)
    diagnostic : Optional[str] = None
    age        : Optional[str] = None
    note       : Optional[str] = None


class PatientAdmissionResponse(BaseModel):
    id                     : UUID
    patient_id             : UUID
    admission_no           : int
    bed_no                 : Optional[str]      = None
    diagnostic             : Optional[str]      = None
    age                    : Optional[str]      = None
    date_in                : datetime
    date_out               : Optional[datetime] = None
    discharge_type_code    : Optional[str]      = None
    discharge_type_name    : Optional[str]      = None
    discharge_type_name_kh : Optional[str]      = None
    admission_status       : str                = "ADMITTED"
    note                   : Optional[str]      = None
    created_datetime       : datetime

    model_config = ConfigDict(from_attributes = True)


class PatientUpdate(BaseModel):
    patient_code        : Optional[str]      = None
    bed_no              : Optional[str]      = Field(None, max_length = 50)
    full_name           : Optional[str]      = None
    sex                 : Optional[str]      = None
    age                 : Optional[str]      = None
    diagnostic          : Optional[str]      = None
    pob_province        : Optional[str]      = None
    date_in             : Optional[datetime] = None
    date_out            : Optional[datetime] = None
    discharge_type_code : Optional[str]      = Field(None, max_length = 50)
    note                : Optional[str]      = None


class PatientReadmit(BaseModel):
    date_in    : datetime      = Field(default_factory = utc_now_naive)
    bed_no     : Optional[str] = Field(None, max_length = 50)
    diagnostic : Optional[str] = None
    age        : Optional[str] = None
    note       : Optional[str] = None


class PatientAdmissionResponse(BaseModel):
    id                     : UUID
    patient_id             : UUID
    admission_no           : int
    bed_no                 : Optional[str]      = None
    diagnostic             : Optional[str]      = None
    age                    : Optional[str]      = None
    date_in                : datetime
    date_out               : Optional[datetime] = None
    discharge_type_code    : Optional[str]      = None
    discharge_type_name    : Optional[str]      = None
    discharge_type_name_kh : Optional[str]      = None
    admission_status       : str                = "ADMITTED"
    note                   : Optional[str]      = None
    created_datetime       : datetime

    model_config = ConfigDict(from_attributes = True)
    status_code         : Optional[str]      = None


class PatientResponse(BaseModel):
    id                     : UUID
    patient_code           : Optional[str]      = None
    bed_no                 : Optional[str]      = None
    full_name              : str
    sex                    : Optional[str]      = None
    age                    : Optional[str]      = None
    diagnostic             : Optional[str]      = None
    pob_province           : Optional[str]      = None
    date_in                : datetime
    date_out               : Optional[datetime] = None
    discharge_type_code    : Optional[str]      = None
    discharge_type_name    : Optional[str]      = None
    discharge_type_name_kh : Optional[str]      = None
    admission_status       : str                = "ADMITTED"
    admission_count        : int                = 1
    note                   : Optional[str]      = None
    status_code            : str
    created_datetime       : datetime
    updated_datetime       : Optional[datetime] = None

    model_config = ConfigDict(from_attributes = True)


class PatientMedicineUsageItem(BaseModel):
    medicine_id    : UUID
    medicine_code  : str
    medicine_name  : str
    category_code  : str
    is_narcotic    : bool          = False
    form_code      : str
    dosage         : Optional[str] = None
    sort_order     : int           = 0
    total_quantity : Decimal
    days_count     : int           = 0


class PatientUsageReportResponse(BaseModel):
    patient_id   : Optional[UUID] = None
    patient_code : Optional[str]  = None
    patient_name : str
    sex          : Optional[str]  = None
    age          : Optional[str]  = None
    diagnostic   : Optional[str]  = None
    pob_province : Optional[str]  = None
    date_in      : Optional[datetime] = None
    start_date   : date
    end_date     : date
    medicines    : List[PatientMedicineUsageItem] = []
