from pydantic import BaseModel, ConfigDict, Field


class HintOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    related_test_case: str = Field(
        description=(
            "Only the name of the failing test the hint is about, copied exactly from the "
            "list of failing test names. No input, output or other text."
        )
    )
    hint: str = Field(description="The hint for the student, in Serbian, with no code.")
