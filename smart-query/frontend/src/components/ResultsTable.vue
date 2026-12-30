<script setup lang="ts">
import { computed } from 'vue'

import type { PreviewCell, PreviewColumn } from '@/types/sse'

const MAX_ROWS = 200

const props = defineProps<{
  columns: PreviewColumn[]
  rows: PreviewCell[][]
  rowCount: number
  truncated?: boolean
}>()

/** At most 200 rows; no virtual scrolling by design. */
const visibleRows = computed(() => props.rows.slice(0, MAX_ROWS))
const hiddenByCap = computed(() => Math.max(0, props.rows.length - MAX_ROWS))

function display(cell: PreviewCell | undefined): string {
  // Decimal values arrive as JSON strings and stay strings: never coerce to
  // Number, which would lose precision (e.g. "123.4500").
  if (cell === null || cell === undefined) return ''
  return String(cell)
}
</script>

<template>
  <div class="table-block">
    <p class="meta">
      共 {{ rowCount }} 行<template v-if="truncated">（结果已截断）</template>
      <template v-if="hiddenByCap > 0">，界面仅显示前 {{ MAX_ROWS }} 行</template>
    </p>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th v-for="column in columns" :key="column.name">
              {{ column.name }}
              <span class="col-type">{{ column.type }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="visibleRows.length === 0">
            <td :colspan="Math.max(1, columns.length)" class="empty">查询结果为空</td>
          </tr>
          <tr v-for="(row, rowIndex) in visibleRows" :key="`row-${rowIndex}`">
            <td v-for="(column, colIndex) in columns" :key="`cell-${rowIndex}-${colIndex}`">
              <span v-if="row[colIndex] === null || row[colIndex] === undefined" class="null">
                NULL
              </span>
              <template v-else>{{ display(row[colIndex]) }}</template>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.meta {
  color: var(--muted);
  font-size: 0.8rem;
  margin: 0 0 0.4rem;
}
.table-wrap {
  overflow: auto;
  max-height: 480px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
table {
  border-collapse: collapse;
  width: 100%;
  font-size: 0.85rem;
}
th,
td {
  padding: 0.4rem 0.6rem;
  border-bottom: 1px solid var(--border);
  text-align: left;
  white-space: nowrap;
}
th {
  position: sticky;
  top: 0;
  background: var(--surface);
  font-weight: 600;
}
.col-type {
  color: var(--muted);
  font-weight: 400;
  font-size: 0.72rem;
  margin-left: 0.25rem;
}
.null {
  color: var(--muted);
  font-style: italic;
}
.empty {
  text-align: center;
  color: var(--muted);
  padding: 1rem;
}
</style>
