/* 总览灯覆盖：直接读取后端账实灯，禁止页上硬编码「口径已齐」。 */
window.BG_PAINT_01 = {
  title: "见证封存未校验锁定态",
  apply(summary) {
    if (!summary) return summary;
    // 只透传后端 paint_chip（缺锁封存红案时不得被覆盖成假绿）
    return summary;
  },
};
