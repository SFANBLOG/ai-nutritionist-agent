from datetime import date
from typing import List
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.memory import MealRecord
from app.models.recipe import MealType
from app.models.user import User
from app.agents.workflow import _orm_to_profile
from app.services.recipe_generator import RecipeGenerator

router = APIRouter(prefix='/meal-records', tags=['饮食记录'])

class MealInput(BaseModel):
    record_date: date
    meal_type: MealType
    foods: List[str] = Field(min_length=1, max_length=50)
    calories: float = Field(default=0, ge=0, le=10000)
    protein: float = Field(default=0, ge=0, le=1000)
    carbohydrate: float = Field(default=0, ge=0, le=2000)
    fat: float = Field(default=0, ge=0, le=1000)
    fiber: float = Field(default=0, ge=0, le=1000)
    note: str = Field(default='', max_length=1000)

def serialize(row):
    return {k: (getattr(row,k).value if k == 'meal_type' else getattr(row,k)) for k in ('id','record_date','meal_type','foods','calories','protein','carbohydrate','fat','fiber','note')}

@router.get('/')
def list_records(record_date: date, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(MealRecord).filter(MealRecord.user_id == user.id, MealRecord.record_date == record_date).order_by(MealRecord.id).all()
    return {'target_calories': RecipeGenerator().estimate_target_calories(_orm_to_profile(user)), 'records': [serialize(r) for r in rows], 'totals': {k: round(sum(getattr(r,k) or 0 for r in rows), 1) for k in ('calories','protein','carbohydrate','fat','fiber')}}

@router.get('/trends')
def trends(date_from: date, date_to: date, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if date_from > date_to or (date_to - date_from).days > 365:
        raise HTTPException(status_code=400, detail='日期范围无效，最多查询 366 天')
    rows = db.query(MealRecord).filter(MealRecord.user_id == user.id, MealRecord.record_date >= date_from, MealRecord.record_date <= date_to).order_by(MealRecord.record_date).all()
    daily = {}
    for row in rows:
        key = row.record_date.isoformat()
        entry = daily.setdefault(key, {'date': key, 'records': 0, 'calories': 0, 'protein': 0, 'carbohydrate': 0, 'fat': 0})
        entry['records'] += 1
        for k in ('calories', 'protein', 'carbohydrate', 'fat'):
            entry[k] = round(entry[k] + (getattr(row, k) or 0), 1)
    return {'days': list(daily.values()), 'note': '仅包含有记录的日期；未填写的营养值按零计，不能代表完整摄入。'}

@router.post('/', status_code=201)
def add_record(payload: MealInput, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = MealRecord(user_id=user.id, source='manual', **payload.model_dump())
    db.add(row); db.commit(); db.refresh(row)
    return serialize(row)

@router.delete('/{record_id}')
def delete_record(record_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.query(MealRecord).filter(MealRecord.id == record_id, MealRecord.user_id == user.id).first()
    if row is None: raise HTTPException(status_code=404, detail='记录不存在')
    db.delete(row); db.commit()
    return {'ok': True}
