"""
Schemas for the models and model versions stored in the system.
These schemas are used for validation and serialization/deserialization of data (Pydantic models).

Classes: 
    - ModelCreate: Represents the required data to create a new model.
    - Model: Inherits from ModelCreate and adds the created_at_ms field.
    
    - ModelVersionCreate: Represents the required data to create a new model version.
    - ModelVersion: Inherits from ModelVersionCreate and adds the created_at_ms field.

    - ModelUpdate: Represents the data to update an existing model.
    - VersionUpdate: Represents the data to update an existing model version.
    - InferenceEvent: Represents an inference event with validation for success and error states.

"""

from typing import Literal
from pydantic import BaseModel, Field, model_validator



# ModelCreate represents the required/necessary data to create a new model
class ModelCreate(BaseModel):
    model_id: str
    name: str
    description: str
    status: Literal["active", "archived"] = "active"

# Model inherits from ModelCreate all fields required to create a model 
# + the created_at_ms field which is set by the system when the model is created
# Model represents a model stored in the system
class Model(ModelCreate):
    created_at_ms: int = Field(ge=0)


# ModelVersionCreate represents the required/necessary data to create a new model version
class ModelVersionCreate(BaseModel):
    version_id: str
    model_id: str
    version_label: str
    context_window: int = Field(gt=0)
    status: Literal["active", "archived"] = "active"

# ModelVersion inherits from ModelVersionCreate all fields required to create a model version
# + the created_at_ms field which is set by the system when the model version is created
# ModelVersion represents a model version stored in the system
class ModelVersion(ModelVersionCreate):
    created_at_ms: int = Field(ge=0)

class ModelUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


class VersionUpdate(BaseModel):
    version_label: str


class InferenceEvent(BaseModel):
    request_id: str
    model_id: str
    version_id: str

    timestamp_ms: int

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    latency_ms: float = Field(ge=0)

    status: Literal["success", "error"]
    error_type: str | None = None
    error_message: str | None = None

    @model_validator(mode="after")
    def validate_result(self):
        if self.status == "success":
            if self.error_type is not None:
                raise ValueError(
                    "Successful events cannot have an error type"
                )

        if self.status == "error":
            if self.error_type is None:
                raise ValueError(
                    "Failed events need an error type"
                )

        return self
