<template>
  <div class="max-w-4xl mx-auto space-y-4">
    <h2 class="text-xl font-bold">饮食记录</h2>
    <p>记录实际吃过的食物；营养数值需自行填写，留空按 0 计算。</p>
    <el-date-picker v-model="day" type="date" value-format="YYYY-MM-DD" @change="load" />
    <el-card>
      <div>当日合计：{{ totals.calories || 0 }} / 参考目标 {{ target }} kcal · 蛋白质 {{ totals.protein || 0 }} g · 碳水 {{ totals.carbohydrate || 0 }} g · 脂肪 {{ totals.fat || 0 }} g</div>
      <el-table :data="records"><el-table-column prop="meal_type" label="餐次" /><el-table-column label="食物"><template #default="{row}">{{ row.foods.join('、') }}</template></el-table-column><el-table-column prop="calories" label="热量 kcal" /><el-table-column label="操作"><template #default="{row}"><el-button type="danger" link @click="remove(row.id)">删除</el-button></template></el-table-column></el-table>
    </el-card>
    <el-card><h3>摄入趋势</h3><el-date-picker v-model="range" type="daterange" value-format="YYYY-MM-DD" start-placeholder="开始" end-placeholder="结束"/><el-button @click="loadTrends">查询</el-button><p>仅展示有记录的日期；未填写的营养值按零计。</p><el-table :data="trendDays"><el-table-column prop="date" label="日期"/><el-table-column prop="records" label="餐数"/><el-table-column prop="calories" label="热量 kcal"/><el-table-column prop="protein" label="蛋白质 g"/><el-table-column prop="carbohydrate" label="碳水 g"/><el-table-column prop="fat" label="脂肪 g"/></el-table></el-card>
    <el-card><h3>添加一餐</h3><el-form label-position="top" @submit.prevent="save">
      <el-form-item label="餐次"><el-select v-model="form.meal_type"><el-option v-for="m in meals" :key="m[0]" :value="m[0]" :label="m[1]" /></el-select></el-form-item>
      <el-form-item label="食物（用逗号分隔）"><el-input v-model="foods" /></el-form-item>
      <el-form-item v-for="n in nutrients" :key="n[0]" :label="n[1]"><el-input-number v-model="form[n[0]]" :min="0" :max="10000" /></el-form-item>
      <el-button type="primary" native-type="submit" :disabled="!foods.trim()">保存</el-button>
    </el-form></el-card>
  </div>
</template>
<script setup>
import { ref, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api'
const day = ref(new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date()))
const meals = [['breakfast','早餐'],['lunch','午餐'],['dinner','晚餐'],['snack','加餐']]
const nutrients = [['calories','热量 kcal'],['protein','蛋白质 g'],['carbohydrate','碳水 g'],['fat','脂肪 g'],['fiber','膳食纤维 g']]
const form = ref({ meal_type:'breakfast', calories:0, protein:0, carbohydrate:0, fat:0, fiber:0 })
const range = ref([]); const trendDays = ref([])
async function loadTrends() { if (range.value?.length === 2) trendDays.value = (await api.mealRecords.trends(range.value[0], range.value[1])).days }
const foods = ref(''); const records = ref([]); const totals = ref({}); const target = ref(0)
async function load() { if (!day.value) return; const data = await api.mealRecords.list(day.value); records.value = data.records; totals.value = data.totals; target.value = data.target_calories }
async function save() { const items = foods.value.split(/[,，、]/).map(x => x.trim()).filter(Boolean); if (!items.length) return; await api.mealRecords.add({ ...form.value, record_date:day.value, foods:items }); foods.value=''; for (const [key] of nutrients) form.value[key] = 0; ElMessage.success('已保存'); await load() }
async function remove(id) { await api.mealRecords.remove(id); await load() }
onMounted(load)
</script>
