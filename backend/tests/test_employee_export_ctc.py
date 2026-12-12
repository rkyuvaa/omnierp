import asyncio
import io
import openpyxl
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.hr_models import HREmployee, HRSalaryComponent, HRSalaryTemplate
from app.models import User
from app.routers.hr_employees import export_employees_excel


def test_employee_export_includes_ctc():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    admin = User(name="Admin", email="admin@test.com", password_hash="x", is_superadmin=True, is_active=True)
    db.add(admin)
    db.flush()

    c_basic = HRSalaryComponent(
        name="Basic", code="BASIC", component_type="earning", calc_type="percentage_of_ctc", calc_value=50, sort_order=1, is_active=True
    )
    c_hra = HRSalaryComponent(
        name="HRA", code="HRA", component_type="earning", calc_type="percentage_of_ctc", calc_value=50, sort_order=2, is_active=True
    )
    c_pf = HRSalaryComponent(
        name="Employer PF", code="EMP_PF", component_type="employer_contribution", calc_type="fixed", calc_value=1800, sort_order=3, is_active=True
    )
    db.add_all([c_basic, c_hra, c_pf])
    db.flush()

    tpl = HRSalaryTemplate(
        name="Standard",
        components=[
            {"component_id": c_basic.id},
            {"component_id": c_hra.id},
            {"component_id": c_pf.id},
        ],
    )
    db.add(tpl)
    db.flush()

    emp1 = HREmployee(
        employee_id="E001",
        name="Alice",
        basic_salary=20000,
        salary_template_id=tpl.id,
        is_active=True,
    )
    emp2 = HREmployee(
        employee_id="E002",
        name="Bob",
        basic_salary=15000,
        is_active=True,
    )
    db.add_all([emp1, emp2])
    db.commit()

    resp = export_employees_excel(db=db, current_user=admin)

    async def _read():
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, (bytes, bytearray)) else chunk.encode("utf-8"))
        return b"".join(chunks)

    xlsx_bytes = asyncio.run(_read())
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    ws = wb.active
    headers = [cell.value for cell in ws[1]]
    assert "Basic Salary" in headers
    assert "CTC" in headers
    ctc_col = headers.index("CTC") + 1
    assert ws.cell(row=2, column=ctc_col).value == 21800.0
    assert ws.cell(row=3, column=ctc_col).value == 15000.0
