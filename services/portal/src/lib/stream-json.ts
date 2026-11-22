/** 连续 JSON 对象流增量解析器(BentoML pydantic 生成器线格式:无分隔符 JSON 拼接)。
 *  feed() 喂入新数据块,返回本次解出的完整对象数组;未闭合的尾部保留在缓冲。
 *  逐字符深度扫描;字符串内的花括号/转义正确处理。 */

export class StreamJSONDecoder {
  private buffer = "";

  /** 喂入数据块,返回完整解出的对象列表。 */
  feed(piece: string): Record<string, unknown>[] {
    this.buffer += piece;
    const out: Record<string, unknown>[] = [];
    let depth = 0;
    let start = -1;
    let inString = false;
    let escape = false;
    for (let i = 0; i < this.buffer.length; i++) {
      const ch = this.buffer[i];
      if (inString) {
        if (escape) escape = false;
        else if (ch === "\\") escape = true;
        else if (ch === '"') inString = false;
        continue;
      }
      if (ch === '"') inString = true;
      else if (ch === "{") {
        if (depth === 0) start = i;
        depth += 1;
      } else if (ch === "}") {
        depth -= 1;
        if (depth === 0 && start >= 0) {
          const slice = this.buffer.slice(start, i + 1);
          try {
            out.push(JSON.parse(slice) as Record<string, unknown>);
          } catch {
            // 半截坏块:丢弃(理论不出现在合法流)
          }
          this.buffer = this.buffer.slice(i + 1);
          i = -1; // 重新从头扫剩余缓冲
        }
      }
    }
    return out;
  }
}
