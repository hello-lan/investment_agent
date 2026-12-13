/* 聊天 Markdown 图表渲染
 *
 * Agent 用 ```chart 代码块输出 JSON 数据，这里负责：
 *   1. extract()        —— 从 Markdown 源码里抽出图表块，替换成占位符
 *   2. substitute()     —— marked 渲染后把占位符替换成图表卡片骨架
 *   3. enhance()        —— 解析 JSON、建 ECharts 实例、生成可折叠数据表
 *   4. dispose() 等     —— 重渲染 / 切会话时释放实例，分享导出时转 PNG
 *
 * 约定见 agent/prompts/platform/chart-output.md。
 */
(function (window, document) {
  'use strict';

  var MAX_CATEGORIES = 60;
  var MAX_CANDLESTICK = 120;
  var MAX_SERIES = 12;
  var MAX_SPEC_BYTES = 65536;
  var CHART_LANGS = { chart: 1, 'chart-json': 1, json_chart: 1 };
  var TOKEN_RE = /@@CHART_BLOCK_(\d+)@@/g;
  /* A股习惯：红涨绿跌 */
  var UP_COLOR = '#c45656';
  var DOWN_COLOR = '#2f7d4a';

  var PALETTE = [
    '#4a5580', '#7a8bb5', '#b08d57', '#5d8a7a',
    '#a56a72', '#8a7ba8', '#6c8fa6', '#a89a6c'
  ];

  /* el -> {chart, ro} */
  var instances = new Map();
  /* 等待 echarts 加载的元素 */
  var pendingEls = new Set();
  var echartsWatcherBound = false;

  /* ---------------- 工具 ---------------- */

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function cssVar(name, fallback) {
    try {
      var v = window.getComputedStyle(document.documentElement).getPropertyValue(name);
      v = (v || '').trim();
      return v || fallback;
    } catch (_) {
      return fallback;
    }
  }

  function fmtNumber(value, unit) {
    if (value == null || value === '' || !isFinite(value)) return '—';
    var n = Number(value);
    var text;
    if (Math.abs(n) >= 10000) {
      text = n.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
    } else {
      text = String(Math.round(n * 10000) / 10000);
    }
    return unit ? text + unit : text;
  }

  /* ---------------- 1. 抽取图表块 ---------------- */

  function fenceInfo(line) {
    var m = /^\s{0,3}(`{3,}|~{3,})\s*([^\s`]*)\s*$/.exec(line);
    if (!m) return null;
    return { fence: m[1], lang: (m[2] || '').toLowerCase() };
  }

  function extract(src) {
    var text = String(src == null ? '' : src);
    var lines = text.split('\n');
    var out = [];
    var blocks = [];
    var i = 0;

    while (i < lines.length) {
      var open = fenceInfo(lines[i]);
      if (!open || !CHART_LANGS[open.lang]) {
        out.push(lines[i]);
        i++;
        continue;
      }
      var fenceChar = open.fence.charAt(0);
      var fenceLen = open.fence.length;
      var body = [];
      var closed = false;
      i++;
      while (i < lines.length) {
        var close = /^\s{0,3}(`{3,}|~{3,})\s*$/.exec(lines[i]);
        if (close && close[1].charAt(0) === fenceChar && close[1].length >= fenceLen) {
          closed = true;
          i++;
          break;
        }
        body.push(lines[i]);
        i++;
      }
      var index = blocks.length;
      blocks.push({ index: index, raw: body.join('\n'), complete: closed });
      out.push('@@CHART_BLOCK_' + index + '@@');
    }
    return { text: out.join('\n'), blocks: blocks };
  }

  /* ---------------- 2. 占位骨架 ---------------- */

  function placeholderHtml(block) {
    var encoded = '';
    try {
      encoded = encodeURIComponent(block.raw || '');
    } catch (_) {
      encoded = '';
    }
    var pending = block.complete
      ? '<div class="md-chart-pending"><span class="md-chart-spinner"></span>图表渲染中…</div>'
      : '<div class="md-chart-pending"><span class="md-chart-spinner"></span>图表生成中…</div>';
    return '<div class="md-chart" data-chart="' + encoded + '" data-index="' + (block.index || 0) + '">' +
      pending +
      '</div>';
  }

  /** 把 marked 渲染结果里的占位符替换成图表卡片骨架。 */
  function substitute(html, blocks) {
    var src = String(html == null ? '' : html);
    if (!blocks || !blocks.length) return src;
    // marked 会把独占一行的占位符包成 <p>...</p>，先整段替换，避免留下空段落
    src = src.replace(/<p>\s*@@CHART_BLOCK_(\d+)@@\s*<\/p>/g, function (_, n) {
      var b = blocks[Number(n)];
      return b ? placeholderHtml(b) : '';
    });
    src = src.replace(TOKEN_RE, function (_, n) {
      var b = blocks[Number(n)];
      return b ? placeholderHtml(b) : '';
    });
    return src;
  }

  /* ---------------- 3. spec 解析与校验 ---------------- */

  function isNum(v) {
    return typeof v === 'number' && isFinite(v);
  }

  function normalizeChartType(type) {
    var t = String(type || '').toLowerCase();
    if (t === 'kline') return 'candlestick';
    return t;
  }

  function parseOhlcItem(item) {
    if (!Array.isArray(item) || item.length < 4) return null;
    var open = item[0];
    var close = item[1];
    var low = item[2];
    var high = item[3];
    if (![open, close, low, high].every(isNum)) return null;
    return [open, close, low, high];
  }

  function parseCandlestickSpec(spec, out) {
    if (!Array.isArray(spec.categories) || !spec.categories.length) {
      return { error: 'K线图缺少 categories 数组' };
    }
    if (!Array.isArray(spec.ohlc) || !spec.ohlc.length) {
      return { error: 'K线图缺少 ohlc 数组' };
    }
    if (spec.categories.length !== spec.ohlc.length) {
      return { error: 'categories 与 ohlc 长度须一致' };
    }
    if (spec.categories.length > MAX_CANDLESTICK) {
      return { error: 'K线根数过多（上限 ' + MAX_CANDLESTICK + '）' };
    }
    var categories = [];
    var ohlc = [];
    var volumes = null;
    var hasVolumes = Array.isArray(spec.volumes);
    if (hasVolumes && spec.volumes.length !== spec.categories.length) {
      return { error: 'volumes 与 categories 长度须一致' };
    }
    if (hasVolumes) volumes = [];

    for (var i = 0; i < spec.categories.length; i++) {
      var candle = parseOhlcItem(spec.ohlc[i]);
      if (!candle) {
        return { error: 'ohlc[' + i + '] 须为 [open, close, low, high] 数字数组' };
      }
      categories.push(String(spec.categories[i]));
      ohlc.push(candle);
      if (hasVolumes) {
        var vol = spec.volumes[i];
        volumes.push(isNum(vol) ? vol : null);
      }
    }
    out.categories = categories;
    out.ohlc = ohlc;
    out.volumes = volumes;
    out.unit = out.unit || '元';
    return { spec: out };
  }

  function parseSpec(encoded) {
    if (!encoded) return { error: '图表数据为空' };
    var raw;
    try {
      raw = decodeURIComponent(encoded);
    } catch (_) {
      return { error: '图表数据编码异常' };
    }
    if (raw.length > MAX_SPEC_BYTES) return { error: '图表数据过大，已跳过渲染' };
    var spec;
    try {
      spec = JSON.parse(raw);
    } catch (_) {
      return { error: '图表数据不是合法 JSON' };
    }
    if (!spec || typeof spec !== 'object' || Array.isArray(spec)) {
      return { error: '图表数据格式不正确' };
    }
    var type = normalizeChartType(spec.type);
    if (['line', 'bar', 'area', 'pie', 'candlestick'].indexOf(type) < 0) {
      return { error: '不支持的图表类型：' + (spec.type || '未指定') };
    }
    var out = {
      type: type,
      title: spec.title ? String(spec.title) : '',
      subtitle: spec.subtitle ? String(spec.subtitle) : '',
      unit: spec.unit ? String(spec.unit) : '',
      source: spec.source ? String(spec.source) : '',
      stack: !!spec.stack
    };

    if (type === 'candlestick') {
      return parseCandlestickSpec(spec, out);
    }

    if (type === 'pie') {
      if (!Array.isArray(spec.data) || !spec.data.length) {
        return { error: '饼图缺少 data 数组' };
      }
      if (spec.data.length > MAX_CATEGORIES) {
        return { error: '饼图扇区过多（上限 ' + MAX_CATEGORIES + '）' };
      }
      out.data = spec.data.map(function (item) {
        var name = item && item.name != null ? String(item.name) : '';
        var value = item ? item.value : null;
        return { name: name, value: isNum(value) ? value : null };
      });
      return { spec: out };
    }

    if (!Array.isArray(spec.categories) || !spec.categories.length) {
      return { error: '缺少 categories 数组' };
    }
    if (spec.categories.length > MAX_CATEGORIES) {
      return { error: 'x 轴数据点过多（上限 ' + MAX_CATEGORIES + '）' };
    }
    if (!Array.isArray(spec.series) || !spec.series.length) {
      return { error: '缺少 series 数组' };
    }
    if (spec.series.length > MAX_SERIES) {
      return { error: '系列过多（上限 ' + MAX_SERIES + '）' };
    }
    out.categories = spec.categories.map(function (c) { return String(c); });
    out.series = spec.series.map(function (s, idx) {
      var name = s && s.name != null ? String(s.name) : ('系列' + (idx + 1));
      var data = (s && Array.isArray(s.data)) ? s.data : [];
      var axis = s && String(s.axis || '').toLowerCase() === 'right' ? 'right' : 'left';
      return {
        name: name,
        axis: axis,
        data: out.categories.map(function (_, i) {
          var v = data[i];
          return isNum(v) ? v : null;
        })
      };
    });
    return { spec: out };
  }

  /* ---------------- 数据表 ---------------- */

  function dataTableHtml(spec) {
    var head = '';
    var rows = '';
    if (spec.type === 'candlestick') {
      var hasVol = Array.isArray(spec.volumes);
      head = '<tr><th>日期</th><th>开</th><th>高</th><th>低</th><th>收</th>' +
        (hasVol ? '<th>成交量</th>' : '') + '</tr>';
      rows = spec.categories.map(function (c, i) {
        var o = spec.ohlc[i];
        return '<tr><td>' + esc(c) + '</td>' +
          '<td>' + esc(fmtNumber(o[0], '')) + '</td>' +
          '<td>' + esc(fmtNumber(o[3], '')) + '</td>' +
          '<td>' + esc(fmtNumber(o[2], '')) + '</td>' +
          '<td>' + esc(fmtNumber(o[1], '')) + '</td>' +
          (hasVol ? '<td>' + esc(fmtNumber(spec.volumes[i], '')) + '</td>' : '') +
          '</tr>';
      }).join('');
    } else if (spec.type === 'pie') {
      head = '<tr><th>' + esc('项目') + '</th><th>' + esc(spec.unit ? '数值(' + spec.unit + ')' : '数值') + '</th></tr>';
      rows = spec.data.map(function (d) {
        return '<tr><td>' + esc(d.name) + '</td><td>' + esc(fmtNumber(d.value, '')) + '</td></tr>';
      }).join('');
    } else {
      var unitTag = spec.unit ? '(' + spec.unit + ')' : '';
      head = '<tr><th>' + esc('项目') + '</th>' +
        spec.series.map(function (s) { return '<th>' + esc(s.name + unitTag) + '</th>'; }).join('') +
        '</tr>';
      rows = spec.categories.map(function (c, i) {
        return '<tr><td>' + esc(c) + '</td>' +
          spec.series.map(function (s) {
            return '<td>' + esc(fmtNumber(s.data[i], '')) + '</td>';
          }).join('') +
          '</tr>';
      }).join('');
    }
    return '<details class="md-chart-data"><summary>查看数据</summary>' +
      '<div class="md-chart-table-wrap"><table><thead>' + head + '</thead><tbody>' + rows + '</tbody></table></div>' +
      '</details>';
  }

  /* ---------------- 4. ECharts 配置 ---------------- */

  function buildCandlestickOption(spec, text2, text3, border) {
    var hasVol = Array.isArray(spec.volumes);
    var unit = spec.unit || '';
    var option = {
      animation: false,
      color: PALETTE,
      textStyle: {
        fontFamily: '-apple-system, BlinkMacSystemFont, Segoe UI, PingFang SC, Microsoft YaHei, sans-serif',
        fontSize: 12
      },
      legend: { show: false },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: '#ffffff',
        borderColor: border,
        textStyle: { color: text2, fontSize: 12 },
        axisPointer: { type: 'cross' },
        formatter: function (params) {
          if (!params || !params.length) return '';
          var idx = params[0].dataIndex;
          var ohlc = spec.ohlc[idx];
          if (!ohlc) return '';
          var lines = [
            esc(spec.categories[idx]),
            '开：' + esc(fmtNumber(ohlc[0], unit)),
            '收：' + esc(fmtNumber(ohlc[1], unit)),
            '低：' + esc(fmtNumber(ohlc[2], unit)),
            '高：' + esc(fmtNumber(ohlc[3], unit))
          ];
          if (hasVol) {
            lines.push('量：' + esc(fmtNumber(spec.volumes[idx], '')));
          }
          return lines.join('<br/>');
        }
      },
      dataZoom: [
        { type: 'inside', xAxisIndex: hasVol ? [0, 1] : [0], start: 0, end: 100 },
        {
          type: 'slider',
          xAxisIndex: hasVol ? [0, 1] : [0],
          height: 18,
          bottom: 4,
          borderColor: border,
          fillerColor: 'rgba(74, 85, 128, 0.12)',
          handleSize: '80%',
          textStyle: { color: text3, fontSize: 10 }
        }
      ]
    };

    if (hasVol) {
      option.grid = [
        { left: 8, right: 16, top: unit ? 28 : 12, height: '52%', containLabel: true },
        { left: 8, right: 16, top: '68%', height: '16%', containLabel: true }
      ];
      option.xAxis = [
        {
          type: 'category',
          data: spec.categories,
          boundaryGap: true,
          axisLine: { lineStyle: { color: border } },
          axisTick: { show: false },
          axisLabel: { show: false },
          min: 'dataMin',
          max: 'dataMax'
        },
        {
          type: 'category',
          gridIndex: 1,
          data: spec.categories,
          boundaryGap: true,
          axisLine: { lineStyle: { color: border } },
          axisTick: { show: false },
          axisLabel: { color: text3, fontSize: 10, hideOverlap: true },
          min: 'dataMin',
          max: 'dataMax'
        }
      ];
      option.yAxis = [
        {
          type: 'value',
          name: unit,
          scale: true,
          nameTextStyle: { color: text3, fontSize: 11 },
          axisLabel: { color: text3, fontSize: 11 },
          axisLine: { show: false },
          splitLine: { lineStyle: { color: border, type: 'dashed' } }
        },
        {
          type: 'value',
          gridIndex: 1,
          scale: true,
          axisLabel: { color: text3, fontSize: 10, showMaxLabel: false },
          axisLine: { show: false },
          splitLine: { show: false }
        }
      ];
      option.series = [
        {
          name: 'K线',
          type: 'candlestick',
          data: spec.ohlc,
          itemStyle: {
            color: UP_COLOR,
            color0: DOWN_COLOR,
            borderColor: UP_COLOR,
            borderColor0: DOWN_COLOR
          }
        },
        {
          name: '成交量',
          type: 'bar',
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: spec.volumes.map(function (v, i) {
            var candle = spec.ohlc[i];
            var up = candle && candle[1] >= candle[0];
            return {
              value: v,
              itemStyle: { color: up ? UP_COLOR : DOWN_COLOR, opacity: 0.7 }
            };
          }),
          barMaxWidth: 10
        }
      ];
    } else {
      option.grid = {
        left: 8,
        right: 16,
        top: unit ? 28 : 12,
        bottom: 36,
        containLabel: true
      };
      option.xAxis = {
        type: 'category',
        data: spec.categories,
        boundaryGap: true,
        axisLabel: { color: text3, fontSize: 11, hideOverlap: true },
        axisLine: { lineStyle: { color: border } },
        axisTick: { show: false }
      };
      option.yAxis = {
        type: 'value',
        name: unit,
        scale: true,
        nameTextStyle: { color: text3, fontSize: 11 },
        axisLabel: { color: text3, fontSize: 11 },
        axisLine: { show: false },
        splitLine: { lineStyle: { color: border, type: 'dashed' } }
      };
      option.series = [{
        name: 'K线',
        type: 'candlestick',
        data: spec.ohlc,
        itemStyle: {
          color: UP_COLOR,
          color0: DOWN_COLOR,
          borderColor: UP_COLOR,
          borderColor0: DOWN_COLOR
        }
      }];
    }
    return option;
  }

  function buildOption(spec) {
    var text2 = cssVar('--c-text-2', '#4a4a4a');
    var text3 = cssVar('--c-text-3', '#7a7a7a');
    var border = cssVar('--c-border', '#e2e4e8');
    var unit = spec.unit || '';
    var valueFormatter = function (v) { return fmtNumber(v, unit); };

    if (spec.type === 'candlestick') {
      return buildCandlestickOption(spec, text2, text3, border);
    }

    var option = {
      color: PALETTE,
      // 字体栈不能带双引号：SVG 渲染器会把 font-family 直接写进属性，引号会让 SVG 非法
      textStyle: {
        fontFamily: '-apple-system, BlinkMacSystemFont, Segoe UI, PingFang SC, Microsoft YaHei, sans-serif',
        fontSize: 12
      },
      tooltip: {
        trigger: spec.type === 'pie' ? 'item' : 'axis',
        confine: true,
        backgroundColor: '#ffffff',
        borderColor: border,
        textStyle: { color: text2, fontSize: 12 },
        valueFormatter: valueFormatter
      },
      legend: {
        bottom: 0,
        type: 'scroll',
        itemWidth: 10,
        itemHeight: 10,
        itemGap: 12,
        textStyle: { color: text3, fontSize: 11 }
      }
    };

    if (spec.type === 'pie') {
      option.tooltip.formatter = function (p) {
        return (p.marker || '') + esc(p.name) + '：' + esc(fmtNumber(p.value, unit)) +
          '（' + p.percent + '%）';
      };
      option.series = [{
        type: 'pie',
        radius: ['38%', '68%'],
        center: ['50%', '46%'],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: '#fff', borderWidth: 2 },
        label: { color: text2, fontSize: 11, formatter: '{b} {d}%' },
        labelLine: { lineStyle: { color: border } },
        data: spec.data.map(function (d) { return { name: d.name, value: d.value }; })
      }];
      return option;
    }

    var hasRight = spec.series.some(function (s) { return s.axis === 'right'; });

    option.grid = {
      left: 8,
      right: hasRight ? 8 : 16,
      // 留出顶部空间给 y 轴单位名
      top: unit ? 30 : 16,
      bottom: 34,
      containLabel: true
    };
    option.xAxis = {
      type: 'category',
      boundaryGap: spec.type === 'bar',
      data: spec.categories,
      axisLabel: { color: text3, fontSize: 11, hideOverlap: true },
      axisLine: { lineStyle: { color: border } },
      axisTick: { show: false }
    };

    var yAxisBase = {
      type: 'value',
      name: unit,
      nameTextStyle: { color: text3, fontSize: 11, padding: [0, 0, 4, 0] },
      axisLabel: { color: text3, fontSize: 11 },
      axisLine: { show: false },
      splitLine: { lineStyle: { color: border, type: 'dashed' } }
    };
    if (hasRight) {
      var rightAxis = JSON.parse(JSON.stringify(yAxisBase));
      rightAxis.name = '';
      rightAxis.position = 'right';
      rightAxis.splitLine = { show: false };
      option.yAxis = [yAxisBase, rightAxis];
    } else {
      option.yAxis = yAxisBase;
    }

    option.series = spec.series.map(function (s, idx) {
      var base = {
        name: s.name,
        type: spec.type === 'area' ? 'line' : spec.type,
        data: s.data,
        emphasis: { focus: 'series' }
      };
      if (hasRight) base.yAxisIndex = s.axis === 'right' ? 1 : 0;
      if (spec.type === 'line' || spec.type === 'area') {
        base.smooth = true;
        base.symbol = 'circle';
        base.symbolSize = 5;
        base.connectNulls = false;
        base.lineStyle = { width: 2 };
      }
      if (spec.type === 'area') {
        base.areaStyle = { opacity: 0.18 };
        base.stack = spec.stack ? 'total' : undefined;
      }
      if (spec.type === 'bar') {
        base.barMaxWidth = 28;
        base.itemStyle = { borderRadius: [3, 3, 0, 0] };
        base.stack = spec.stack ? 'total' : undefined;
      }
      if (spec.stack && (spec.type === 'area' || spec.type === 'bar')) {
        base.stack = 'total';
      }
      return base;
    });
    return option;
  }

  /* ---------------- 5. 卡片渲染 ---------------- */

  function chartCardHtml(spec) {
    var head = '';
    if (spec.title || spec.subtitle) {
      head = '<div class="md-chart-head">' +
        (spec.title ? '<div class="md-chart-title">' + esc(spec.title) + '</div>' : '') +
        (spec.subtitle ? '<div class="md-chart-sub">' + esc(spec.subtitle) + '</div>' : '') +
        '</div>';
    }
    var foot = spec.source
      ? '<div class="md-chart-source">数据来源：' + esc(spec.source) + '</div>'
      : '';
    var canvasClass = 'md-chart-canvas';
    if (spec.type === 'candlestick' && Array.isArray(spec.volumes)) {
      canvasClass += ' md-chart-canvas--kline';
    }
    return head +
      '<div class="' + canvasClass + '"></div>' +
      dataTableHtml(spec) +
      foot;
  }

  function errorCardHtml(message, spec) {
    return '<div class="md-chart-error">' + esc(message || '图表渲染失败') + '</div>' +
      (spec ? dataTableHtml(spec) : '');
  }

  /* ---------------- 6. 实例管理 ---------------- */

  function bindEchartsRetry() {
    if (echartsWatcherBound) return;
    echartsWatcherBound = true;
    window.addEventListener('load', function () {
      pendingEls.forEach(function (el) { enhance(el); });
    });
  }

  function enhanceChart(el) {
    if (!el || !el.isConnected) return;
    if (instances.has(el)) return;
    if (el.getAttribute('data-ready') === '1') return;

    // 图表需要占满气泡宽度；部分浏览器不支持 :has()，这里补一个 class 兜底
    var msg = el.closest ? el.closest('.msg') : null;
    if (msg) msg.classList.add('has-chart');

    var parsed = parseSpec(el.getAttribute('data-chart'));
    if (parsed.error) {
      el.setAttribute('data-ready', '1');
      el.innerHTML = errorCardHtml(parsed.error, null);
      return;
    }
    var spec = parsed.spec;

    if (!window.echarts) {
      // CDN 未就绪：先降级成数据表，等 window.load 后再补渲染
      pendingEls.add(el);
      bindEchartsRetry();
      el.innerHTML = '<div class="md-chart-error">图表组件未加载，已用数据表代替</div>' + dataTableHtml(spec);
      var fallbackTable = el.querySelector('.md-chart-data');
      if (fallbackTable) fallbackTable.setAttribute('open', 'open');
      return;
    }

    pendingEls.delete(el);
    el.innerHTML = chartCardHtml(spec);
    el.setAttribute('data-ready', '1');

    var canvas = el.querySelector('.md-chart-canvas');
    if (!canvas) return;
    var chart;
    try {
      chart = window.echarts.init(canvas, null, { renderer: 'svg' });
      chart.setOption(buildOption(spec), true);
    } catch (err) {
      if (chart) {
        try { chart.dispose(); } catch (_) {}
      }
      el.innerHTML = errorCardHtml('图表初始化失败', spec);
      return;
    }

    var ro = null;
    if (typeof window.ResizeObserver === 'function') {
      ro = new window.ResizeObserver(function () {
        try { chart.resize(); } catch (_) {}
      });
      ro.observe(canvas);
    }
    instances.set(el, { chart: chart, ro: ro });
  }

  function enhance(rootEl) {
    var root = rootEl || document;
    var nodes = [];
    if (root.querySelectorAll) {
      nodes = Array.prototype.slice.call(root.querySelectorAll('.md-chart'));
    }
    for (var i = 0; i < nodes.length; i++) {
      enhanceChart(nodes[i]);
    }
  }

  function disposeEntry(el, entry) {
    if (entry.ro) {
      try { entry.ro.disconnect(); } catch (_) {}
    }
    if (entry.chart) {
      try { entry.chart.dispose(); } catch (_) {}
    }
    pendingEls.delete(el);
    instances.delete(el);
  }

  function dispose(rootEl) {
    if (!rootEl) {
      instances.forEach(function (entry, el) { disposeEntry(el, entry); });
      return;
    }
    instances.forEach(function (entry, el) {
      if (rootEl === el || (rootEl.contains && rootEl.contains(el))) {
        disposeEntry(el, entry);
      }
    });
  }

  function disposeDetached() {
    instances.forEach(function (entry, el) {
      if (!el.isConnected) disposeEntry(el, entry);
    });
    pendingEls.forEach(function (el) {
      if (!el.isConnected) pendingEls.delete(el);
    });
  }

  /** SVG 渲染器导出的是 svg data URL，转成 PNG 才能被 html2canvas 稳定使用。 */
  function svgDataUrlToPng(url, el) {
    return new Promise(function (resolve) {
      var canvasEl = (el.querySelector && el.querySelector('.md-chart-canvas')) || el;
      var rect = canvasEl.getBoundingClientRect();
      var scale = 2;
      var w = Math.max(1, Math.round(rect.width * scale));
      var h = Math.max(1, Math.round(rect.height * scale));
      var img = new Image();
      img.onload = function () {
        try {
          var canvas = document.createElement('canvas');
          canvas.width = w;
          canvas.height = h;
          var ctx = canvas.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          resolve(canvas.toDataURL('image/png'));
        } catch (_) {
          resolve(url);
        }
      };
      img.onerror = function () { resolve(url); };
      img.src = url;
    });
  }

  function chartToDataUrl(el) {
    if (!el) return Promise.resolve('');
    var entry = instances.get(el);
    if (!entry || !entry.chart) return Promise.resolve('');
    var url = '';
    try {
      url = entry.chart.getDataURL({
        type: 'png',
        pixelRatio: 2,
        backgroundColor: '#ffffff'
      });
    } catch (_) {
      return Promise.resolve('');
    }
    if (!url) return Promise.resolve('');
    if (url.indexOf('data:image/png') === 0) return Promise.resolve(url);
    return svgDataUrlToPng(url, el);
  }

  window.MdCharts = {
    extract: extract,
    substitute: substitute,
    placeholderHtml: placeholderHtml,
    enhance: enhance,
    dispose: dispose,
    disposeDetached: disposeDetached,
    chartToDataUrl: chartToDataUrl,
    parseSpec: parseSpec
  };
})(window, document);
