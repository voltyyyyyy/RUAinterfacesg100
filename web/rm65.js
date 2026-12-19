// RealManRobot/ros2_rm_robot, rm_description/urdf/rm_65.urdf.
// Transform the flange origin back through the six local Z rotations (mm).
function flange(q) {
  let x = 0, y = 0, z = 0;
  for (let i = 5; i >= 0; i--) {
    const a = q[i] * Math.PI / 180;
    const c = Math.cos(a), s = Math.sin(a);
    [x, y] = [c*x - s*y, s*x + c*y];
    switch (i + 1) {
      case 6: [y, z] = [-144 - z, y]; break;
      case 5: [y, z] = [z, -y]; break;
      case 4: [y, z] = [-210 - z, y]; break;
      case 3: [x, y] = [256 - y, x]; break;
      case 2: [x, y, z] = [-y, -z, x]; break;
      case 1: z += 240.5; break;
    }
  }
  return [x, y, z];
}

export function direction(q, joint, delta) {
  if (joint === 6) return [delta > 0 ? '↺ 逆时针' : '↻ 顺时针', '从法兰外侧朝腕部看'];
  if (!q) return ['待反馈', '等待关节角'];
  const next = [...q];
  next[joint - 1] += delta;
  const start = flange(q);
  const d = flange(next).map((v, i) => v - start[i]);
  const max = Math.max(...d.map(Math.abs));
  const axis = d.findIndex(v => Math.abs(v) === max);
  const labels = [['后退 −X', '前进 +X'], ['向右 −Y', '向左 +Y'], ['下降 −Z', '上升 +Z']];
  const detail = d.map((v,i) => 'XYZ'[i] + ' ' + v.toFixed(2)).join(' · ') + ' mm';
  return [max < .05 ? '近似原地' : labels[axis][Number(d[axis] > 0)], detail];
}
