import {
  Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'

export default function QueryChart({
  rows,
}: {
  rows: Array<{ name: string; value: number }>
}) {
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={rows} margin={{ top: 8, right: 12, bottom: 0, left: -16 }}>
        <CartesianGrid stroke="#edf0f5" vertical={false} />
        <XAxis dataKey="name" tickLine={false} axisLine={false} tick={{ fill: '#7b8495', fontSize: 11 }} />
        <YAxis tickLine={false} axisLine={false} tick={{ fill: '#7b8495', fontSize: 11 }} />
        <Tooltip cursor={{ fill: '#f2f6f7' }} />
        <Bar dataKey="value" fill="#168c85" radius={[5, 5, 0, 0]} maxBarSize={48} />
      </BarChart>
    </ResponsiveContainer>
  )
}
