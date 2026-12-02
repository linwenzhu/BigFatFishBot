import fs from 'node:fs/promises'
import { SpreadsheetFile, Workbook } from '@oai/artifact-tool'

const [input, output, preview] = process.argv.slice(2)
if (!input || !output) throw new Error('Use: review_workbook.mjs anonymous.json scores.xlsx [preview.png]')
const packageData = JSON.parse(await fs.readFile(input, 'utf8'))
const wb = Workbook.create()
const sheet = wb.worksheets.add('综合评分')
const end = 7 + packageData.rows.length
sheet.showGridLines = false
sheet.getRange('A:A').format.columnWidth = 2.83203125
for (const [column, width] of Object.entries({ B: 33, C: 10, D: 58, E: 53, F: 14, G: 13, H: 29 })) {
  sheet.getRange(column + ':' + column).format.columnWidth = width
}
sheet.getRange(`B2:H${end}`).format.font = { name: 'Helvetica Neue', size: 10, color: '#233B50' }
sheet.getRange(`B2:H${end}`).format.verticalAlignment = 'center'
sheet.getRange('B2').values = [['D11 对话盲评']]
sheet.getRange('B2').format.font = { name: 'Helvetica Neue', size: 14, bold: true }
sheet.getRange('B2:H2').format.borders = { bottom: { style: 'thin', color: '#B8C8D2' } }
sheet.getRange('B3').values = [['综合评分']]
sheet.getRange('B5').values = [['每条回复填 0–4 分。严重失误可选「是」或「否」。留空表示未评价。']]
sheet.getRange('B6').values = [[packageData.id]]
sheet.getRange('B6').format.font = { name: 'Helvetica Neue', size: 10, color: '#637988' }
sheet.getRange('B7:H7').values = [packageData.headings]
sheet.getRange('B7:H7').format.fill = '#F2F2F2'
sheet.getRange('B7:H7').format.font = { name: 'Helvetica Neue', size: 10, bold: true }
sheet.getRange('B7:H7').format.horizontalAlignment = 'center'
sheet.getRange('B7:H7').format.rowHeight = 14
const plain = value => typeof value === 'string' && value.startsWith('=') ? "'" + value : value
sheet.getRange(`B8:H${end}`).values = packageData.rows.map(row => row.map(plain))
sheet.getRange(`D8:H${end}`).format.wrapText = true
sheet.getRange(`F8:G${end}`).format.horizontalAlignment = 'center'
sheet.getRange(`F8:H${end}`).format.fill = '#FFF3D1'
sheet.getRange(`F8:F${end}`).setNumberFormat('0')
sheet.dataValidations.add({ range: `F8:F${end}`, rule: {
  type: 'whole', operator: 'between', formula1: 0, formula2: 4,
}})
sheet.getRange(`G8:G${end}`).dataValidation = { rule: { type: 'list', values: ['是', '否'] } }
function displayLines(text, width) {
  return text.split('\n').reduce((total, line) => {
    const units = [...line].reduce((size, ch) => size + (ch.codePointAt(0) > 127 ? 2 : 1), 0)
    return total + Math.max(1, Math.ceil(units / width))
  }, 0)
}
for (const [index, row] of packageData.rows.entries()) {
  const record = sheet.getRange(`B${index + 8}:H${index + 8}`)
  const lines = Math.max(displayLines(row[2], 52), displayLines(row[3], 45))
  record.format.rowHeight = Math.min(398, Math.max(14, lines * 15 + 4))
  record.format.borders = { bottom: { style: 'thin', color: '#E5EBEF' } }
}
sheet.freezePanes.freezeRows(7)
wb.recalculate()
const inspected = sheet.getRange('B7:H8').values
if (inspected[0].length !== 7 || inspected[1][0] !== packageData.rows[0][0]) {
  throw new Error('Anonymous ID and header did not round-trip')
}
const xlsx = await SpreadsheetFile.exportXlsx(wb)
await xlsx.save(output)
if (preview) {
  const rendered = await wb.render({ sheetName: '综合评分', range: 'A1:H11', scale: 1, format: 'png' })
  await fs.writeFile(preview, new Uint8Array(await rendered.arrayBuffer()))
}
