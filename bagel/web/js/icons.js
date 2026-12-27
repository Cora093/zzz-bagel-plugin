function v2RoundRect(g, x, y, w, h, r) {
  const rad = Math.min(r, w / 2, h / 2);
  g.beginPath();
  g.moveTo(x + rad, y);
  g.arcTo(x + w, y, x + w, y + h, rad);
  g.arcTo(x + w, y + h, x, y + h, rad);
  g.arcTo(x, y + h, x, y, rad);
  g.arcTo(x, y, x + w, y, rad);
  g.closePath();
}

// 图标以中心为原点，使用 24 像素的标准坐标。
export function drawMarkerV2(g, kind, size) {
  const scale = size / 24;
  const halo = '#090e16';
  const ink = '#0d1420';
  const hi = '#f7fbff';
  const outerW = size <= 16 ? 3.5 : size <= 24 ? 2.9 : 2.5;

  g.save();
  g.scale(scale, scale);
  g.lineJoin = 'round';
  g.lineCap = 'round';

  const drawShell = (buildPath, fill, strokeW = outerW) => {
    buildPath();
    g.strokeStyle = halo;
    g.lineWidth = strokeW;
    g.stroke();
    g.fillStyle = fill;
    g.fill();
  };

  switch (kind) {
    case 'electronic': {
      // 电子保险箱（方案 B · 实机三灯忠实还原版）：深炭主体 + 左右亮银白厚护框 + 白芯炽红发光屏与双底灯 + 右上电光蓝点
      v2RoundRect(g, -10.7, -7.1, 21.4, 14.2, 2.6);
      g.strokeStyle = halo;
      g.lineWidth = outerW + 0.3;
      g.stroke();
      g.fillStyle = '#1b2636';
      g.fill();

      // 顶部与底部微亮冰银边线
      v2RoundRect(g, -10.2, -6.6, 20.4, 13.2, 2.2);
      g.strokeStyle = '#9bb2ca';
      g.lineWidth = 1.1;
      g.stroke();

      // 左右两侧厚实亮银白金属护框
      g.fillStyle = '#e4edf7';
      v2RoundRect(g, -10.3, -6.6, 3.5, 13.2, 1.8);
      g.fill();
      v2RoundRect(g, 6.8, -6.6, 3.5, 13.2, 1.8);
      g.fill();
      g.fillStyle = '#8fa4bc';
      g.fillRect(-7.5, -5.6, 0.9, 11.2);
      g.fillRect(6.6, -5.6, 0.9, 11.2);

      // 顶部左右两枚暗色卡扣
      g.fillStyle = '#0d141e';
      g.fillRect(-5.8, -7.2, 2.6, 2.0);
      g.fillRect(3.2, -7.2, 2.6, 2.0);

      // 正中超大白芯珊瑚红发光电子屏与屏下红灯线
      v2RoundRect(g, -5.2, -4.8, 10.4, 6.6, 1.6);
      g.fillStyle = '#ff3859';
      g.fill();
      v2RoundRect(g, -3.9, -3.7, 7.8, 4.4, 1.0);
      g.fillStyle = '#ffffff';
      g.fill();
      g.fillStyle = '#ff6b82';
      g.fillRect(-3.6, 2.1, 7.2, 0.9);

      // 底部左右双白芯炽红发光横灯条
      v2RoundRect(g, -9.2, 3.2, 6.4, 2.7, 1.0);
      g.fillStyle = '#ff3355';
      g.fill();
      v2RoundRect(g, -8.4, 3.8, 4.8, 1.4, 0.6);
      g.fillStyle = '#ffffff';
      g.fill();

      v2RoundRect(g, 2.8, 3.2, 6.4, 2.7, 1.0);
      g.fillStyle = '#ff3355';
      g.fill();
      v2RoundRect(g, 3.6, 3.8, 4.8, 1.4, 0.6);
      g.fillStyle = '#ffffff';
      g.fill();

      // 右上角电光蓝指示灯
      g.beginPath();
      g.arc(8.1, -4.3, 1.5, 0, Math.PI * 2);
      g.fillStyle = '#24e0ff';
      g.fill();
      break;
    }

    case 'mechanical': {
      // 机械保险箱：立式方正暖橙红保险柜 + 银灰金属门板 + 圆盘密码转盘
      drawShell(() => {
        g.beginPath();
        g.moveTo(-8.4, -9.6);
        g.lineTo(8.4, -9.6);
        g.lineTo(8.4, 8.2);
        g.lineTo(6.8, 8.2);
        g.lineTo(6.8, 9.8);
        g.lineTo(3.8, 9.8);
        g.lineTo(3.8, 8.2);
        g.lineTo(-3.8, 8.2);
        g.lineTo(-3.8, 9.8);
        g.lineTo(-6.8, 9.8);
        g.lineTo(-6.8, 8.2);
        g.lineTo(-8.4, 8.2);
        g.closePath();
      }, '#df5f3b');
      v2RoundRect(g, -6.0, -7.0, 12.0, 12.8, 1.5);
      g.fillStyle = '#cfd9e3';
      g.fill();
      g.strokeStyle = '#6e2816';
      g.lineWidth = 1.1;
      g.stroke();
      g.beginPath();
      g.arc(0, -0.6, 4.2, 0, Math.PI * 2);
      g.fillStyle = '#2a3340';
      g.fill();
      g.beginPath();
      g.arc(0, -0.6, 2.3, 0, Math.PI * 2);
      g.strokeStyle = hi;
      g.lineWidth = 1.4;
      g.stroke();
      g.beginPath();
      g.moveTo(-3.2, -0.6);
      g.lineTo(3.2, -0.6);
      g.moveTo(0, -3.8);
      g.lineTo(0, 2.6);
      g.strokeStyle = hi;
      g.lineWidth = 1.2;
      g.stroke();
      break;
    }

    case 'gear': {
      // 武备箱：冷银白扁方战术箱 + 四角亮橙防护包角 + 中间横向锁扣铭牌
      drawShell(() => {
        g.beginPath();
        g.moveTo(-3.8, -6.8);
        g.lineTo(-3.8, -9.2);
        g.lineTo(3.8, -9.2);
        g.lineTo(3.8, -6.8);
        g.lineTo(10.0, -6.8);
        g.lineTo(10.0, 8.0);
        g.lineTo(-10.0, 8.0);
        g.lineTo(-10.0, -6.8);
        g.closePath();
      }, '#e2eaf2');
      g.fillStyle = '#ff9924';
      g.fillRect(-10.0, -6.8, 4.4, 4.2);
      g.fillRect(5.6, -6.8, 4.4, 4.2);
      g.fillRect(-10.0, 3.8, 4.4, 4.2);
      g.fillRect(5.6, 3.8, 4.4, 4.2);
      g.fillStyle = ink;
      g.fillRect(-2.1, -8.1, 4.2, 1.4);
      v2RoundRect(g, -6.4, -1.6, 12.8, 4.4, 1.1);
      g.fillStyle = '#253140';
      g.fill();
      g.fillStyle = '#ffaa33';
      g.fillRect(-2.4, -0.5, 4.8, 2.2);
      break;
    }

    case 'briefcase': {
      // 公文包：暖棕褐色扁平手提公文包 + 顶部提手 + 正面两枚亮金搭扣
      drawShell(() => {
        g.beginPath();
        g.moveTo(-4.2, -5.2);
        g.lineTo(-4.2, -8.8);
        g.lineTo(4.2, -8.8);
        g.lineTo(4.2, -5.2);
        g.lineTo(9.8, -5.2);
        g.lineTo(9.8, 7.8);
        g.lineTo(-9.8, 7.8);
        g.lineTo(-9.8, -5.2);
        g.closePath();
      }, '#b5733b');
      g.fillStyle = ink;
      g.fillRect(-2.3, -7.3, 4.6, 2.1);
      g.strokeStyle = '#5c3412';
      g.lineWidth = 1.9;
      g.beginPath();
      g.moveTo(-9.4, -0.2);
      g.lineTo(9.4, -0.2);
      g.stroke();
      g.fillStyle = '#ffd84d';
      g.fillRect(-6.2, -2.0, 3.0, 4.0);
      g.fillRect(3.2, -2.0, 3.0, 4.0);
      break;
    }

    case 'data_chassis': {
      // 数据机箱（黑水专属）：科技青蓝竖向机箱塔 + 两条亮青发光数据条
      drawShell(() => v2RoundRect(g, -7.2, -10.0, 14.4, 20.0, 2.4), '#25a8c9');
      v2RoundRect(g, -5.0, -7.4, 10.0, 14.8, 1.4);
      g.fillStyle = '#0d2233';
      g.fill();
      g.fillStyle = '#9cfcff';
      v2RoundRect(g, -3.6, -5.2, 7.2, 2.3, 0.7);
      g.fill();
      v2RoundRect(g, -3.6, -1.0, 7.2, 2.3, 0.7);
      g.fill();
      g.beginPath();
      g.arc(0, 4.6, 1.7, 0, Math.PI * 2);
      g.fillStyle = '#53ffc6';
      g.fill();
      break;
    }

    case 'server_rack': {
      // 存盘机柜（黑水专属）：深蓝紫立式三层机柜 + 亮青/淡紫存盘指示槽
      drawShell(() => v2RoundRect(g, -8.2, -10.0, 16.4, 20.0, 2.2), '#5a66db');
      g.fillStyle = '#14193b';
      g.fillRect(-5.8, -7.4, 11.6, 3.8);
      g.fillRect(-5.8, -1.9, 11.6, 3.8);
      g.fillRect(-5.8, 3.6, 11.6, 3.8);
      g.fillStyle = '#8ef5ff';
      g.fillRect(-4.4, -6.2, 5.6, 1.5);
      g.fillStyle = '#d3b8ff';
      g.fillRect(-4.4, -0.7, 5.6, 1.5);
      g.fillStyle = '#8ef5ff';
      g.fillRect(-4.4, 4.8, 5.6, 1.5);
      g.fillStyle = '#73ffc9';
      g.beginPath();
      g.arc(3.8, -5.5, 1.1, 0, Math.PI * 2);
      g.arc(3.8, 0.0, 1.1, 0, Math.PI * 2);
      g.arc(3.8, 5.5, 1.1, 0, Math.PI * 2);
      g.fill();
      break;
    }

    case 'workstation': {
      // 工程电脑（黑水专属）：亮青发光显示器 + 示波折线 + 键盘底座
      drawShell(() => {
        g.beginPath();
        g.moveTo(-9.6, -9.2);
        g.lineTo(9.6, -9.2);
        g.lineTo(9.6, 3.4);
        g.lineTo(2.4, 3.4);
        g.lineTo(2.4, 5.6);
        g.lineTo(8.8, 5.6);
        g.lineTo(9.8, 9.6);
        g.lineTo(-9.8, 9.6);
        g.lineTo(-8.8, 5.6);
        g.lineTo(-2.4, 5.6);
        g.lineTo(-2.4, 3.4);
        g.lineTo(-9.6, 3.4);
        g.closePath();
      }, '#7fa0be');
      v2RoundRect(g, -7.4, -7.0, 14.8, 8.2, 1.1);
      g.fillStyle = '#47ebff';
      g.fill();
      g.strokeStyle = '#092438';
      g.lineWidth = 1.7;
      g.beginPath();
      g.moveTo(-5.4, -2.4);
      g.lineTo(-2.2, -2.4);
      g.lineTo(-0.4, -5.4);
      g.lineTo(1.8, -0.4);
      g.lineTo(3.6, -3.2);
      g.lineTo(5.6, -3.2);
      g.stroke();
      g.fillStyle = '#142336';
      g.fillRect(-6.8, 6.8, 13.6, 1.6);
      break;
    }

    case 'trash': {
      // 垃圾桶：上宽下窄冰白立式桶身 + 钴蓝斜翻盖顶帽
      drawShell(() => {
        g.beginPath();
        g.moveTo(-7.2, -3.2);
        g.lineTo(7.2, -3.2);
        g.lineTo(5.6, 9.6);
        g.lineTo(-5.6, 9.6);
        g.closePath();
      }, '#dcebf7');
      drawShell(() => {
        g.beginPath();
        g.moveTo(-8.8, -3.6);
        g.lineTo(-7.0, -7.8);
        g.lineTo(-2.6, -7.8);
        g.lineTo(-1.8, -9.8);
        g.lineTo(2.4, -9.8);
        g.lineTo(3.2, -7.8);
        g.lineTo(8.8, -5.8);
        g.lineTo(8.8, -2.6);
        g.lineTo(-8.8, -2.6);
        g.closePath();
      }, '#2678ff');
      g.strokeStyle = '#6f8da8';
      g.lineWidth = 1.7;
      g.beginPath();
      g.moveTo(-2.4, -0.2);
      g.lineTo(-1.9, 6.8);
      g.moveTo(2.4, -0.2);
      g.lineTo(1.9, 6.8);
      g.stroke();
      break;
    }

    case 'medical': {
      // 医疗站：高挑正红竖柜 + 上方醒目纯白十字 + 下方取物口
      drawShell(() => v2RoundRect(g, -6.8, -10.2, 13.6, 20.4, 2.2), '#e83544');
      g.fillStyle = hi;
      g.fillRect(-1.7, -7.4, 3.4, 9.2);
      g.fillRect(-4.6, -4.5, 9.2, 3.4);
      v2RoundRect(g, -4.4, 4.2, 8.8, 3.4, 0.9);
      g.fillStyle = '#5c1119';
      g.fill();
      g.fillStyle = '#ffb5bc';
      g.fillRect(-2.6, 5.3, 5.2, 1.2);
      break;
    }

    case 'luggage': {
      // 行李箱与提包：酒红色竖方拉杆箱 + 两条浅米绑带 + 顶部拉杆
      drawShell(() => {
        g.beginPath();
        g.moveTo(-3.4, -5.6);
        g.lineTo(-3.4, -9.8);
        g.lineTo(3.4, -9.8);
        g.lineTo(3.4, -5.6);
        g.lineTo(8.0, -5.6);
        g.lineTo(8.0, 9.4);
        g.lineTo(-8.0, 9.4);
        g.lineTo(-8.0, -5.6);
        g.closePath();
      }, '#b33450');
      g.fillStyle = ink;
      g.fillRect(-1.7, -8.2, 3.4, 2.6);
      g.fillStyle = '#f5dcba';
      g.fillRect(-4.6, -5.2, 2.2, 14.2);
      g.fillRect(2.4, -5.2, 2.2, 14.2);
      break;
    }

    case 'cabinet': {
      // 文件柜：青灰色立式双抽屉铁皮柜 + 抽屉缝与浅色拉手
      drawShell(() => v2RoundRect(g, -7.6, -9.6, 15.2, 19.2, 2.0), '#7a9ab0');
      g.strokeStyle = '#1f3140';
      g.lineWidth = 1.8;
      g.beginPath();
      g.moveTo(-7.0, 0);
      g.lineTo(7.0, 0);
      g.stroke();
      g.strokeRect(-5.4, -7.4, 10.8, 5.8);
      g.strokeRect(-5.4, 1.6, 10.8, 5.8);
      g.fillStyle = hi;
      g.fillRect(-3.2, -5.2, 6.4, 1.8);
      g.fillRect(-3.2, 3.8, 6.4, 1.8);
      break;
    }

    case 'crates': {
      // 箱柜容器：经典暖木棕板条箱 + 框边与对角斜撑
      drawShell(() => v2RoundRect(g, -8.4, -8.4, 16.8, 16.8, 1.8), '#c49258');
      g.strokeStyle = '#523415';
      g.lineWidth = 1.9;
      g.strokeRect(-5.6, -5.6, 11.2, 11.2);
      g.beginPath();
      g.moveTo(-5.2, 5.2);
      g.lineTo(5.2, -5.2);
      g.stroke();
      break;
    }


    default: {
      drawShell(() => {
        g.beginPath();
        g.arc(0, 0, 8, 0, Math.PI * 2);
      }, '#8da8c4');
    }
  }

  g.restore();
}
