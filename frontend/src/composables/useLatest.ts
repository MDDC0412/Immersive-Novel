/**
 * 请求竞态防护：只让「最后一次发起」的响应落地。
 *
 * 前端最常见的隐性 bug 是「旧请求后到，把新状态覆盖掉」——切书时 A 书的列表响应
 * 姗姗来迟，把 B 书的界面刷成 A；切章节时旧章节的正文盖掉新章节。
 * 统一的写法是发请求前领一个序号，`await` 之后确认自己还是最新的：
 *
 * ```ts
 * const latest = useLatest();
 * const token = latest.begin();
 * const data = await api.load(id);
 * if (!latest.isLatest(token)) return;   // 期间又发了别的请求，这次结果作废
 * state.value = data;
 * ```
 *
 * 让在途请求整体失效（关抽屉、离开页面、清空筛选）时调 `invalidate()`。
 */
export function useLatest() {
  let current = 0;

  return {
    /** 领一个序号，同时把它设为最新；返回的 token 在 await 之后用来判断自己是否过期。 */
    begin(): number {
      current += 1;
      return current;
    },
    /** 这次请求还是最新的一次吗？不是就该丢弃结果，别改状态。 */
    isLatest(token: number): boolean {
      return token === current;
    },
    /** 让所有在途请求作废（它们回来时 isLatest 会是 false）。 */
    invalidate(): void {
      current += 1;
    },
  };
}
