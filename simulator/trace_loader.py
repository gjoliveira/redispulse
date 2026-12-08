"""
Reads the csv rows from the Azure LLM inference trace and converts them into instances of TraceRequest model.

TraceRequest (pydantic model): 
    - timestamp: datetime - `TIMESTAMP`
    - input_tokens: int - `ContextTokens`
    - output_tokens: int - `GeneratedTokens`
    - workload: str - workload name (argument to load_trace function)

Results in a list of TraceRequest instances, limited to the specified number of rows (limit argument).

Note:
    - This file guarantees that the trace is loaded in chronological order

"""
import csv
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field


class TraceRequest(BaseModel):
    timestamp: datetime
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    workload: str


def load_trace(file_path: str, workload: str, limit: int = 10):
    requests = []

    with Path(file_path).open(newline="") as file:
        reader = csv.DictReader(file)

        for row in reader:
            request = TraceRequest(
                timestamp=datetime.fromisoformat(row["TIMESTAMP"]),
                input_tokens=int(row["ContextTokens"]),
                output_tokens=int(row["GeneratedTokens"]),
                workload=workload,
            )

            # Validate chronological order
            if requests and request.timestamp < requests[-1].timestamp:
                raise ValueError(
                    f"Trace requests are not chronologically ordered: "
                    f"{request.timestamp} < {requests[-1].timestamp}"
                )

            requests.append(request)

            if len(requests) >= limit:
                break

    return requests
