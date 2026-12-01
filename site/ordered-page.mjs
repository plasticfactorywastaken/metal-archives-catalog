import {compareUpcomingKeys, upcomingKey} from './query.mjs';

// A max heap retains only the earliest N eligible records, regardless of how
// many partitions are scanned. Cursor pagination avoids retaining earlier pages.
export class UpcomingPage {
  constructor(limit, after = null) {
    if (!Number.isInteger(limit) || limit < 1 || limit > 10000) throw new Error('Invalid result page size.');
    this.limit = limit;
    this.after = after;
    this.heap = [];
    this.version = 0;
  }

  add(record) {
    const entry = {key:upcomingKey(record), record};
    if (this.after && compareUpcomingKeys(entry.key, this.after) <= 0) return;
    const heap = this.heap;
    if (heap.length < this.limit) {
      heap.push(entry);
      let child = heap.length - 1;
      while (child > 0) {
        const parent = Math.floor((child - 1) / 2);
        if (compareUpcomingKeys(heap[parent].key, heap[child].key) >= 0) break;
        [heap[parent], heap[child]] = [heap[child], heap[parent]];
        child = parent;
      }
    } else if (compareUpcomingKeys(entry.key, heap[0].key) < 0) {
      heap[0] = entry;
      let parent = 0;
      while (true) {
        let largest = parent;
        for (const child of [parent * 2 + 1, parent * 2 + 2]) {
          if (child < heap.length && compareUpcomingKeys(heap[child].key, heap[largest].key) > 0) largest = child;
        }
        if (largest === parent) break;
        [heap[parent], heap[largest]] = [heap[largest], heap[parent]];
        parent = largest;
      }
    } else return;
    this.version++;
  }

  rows() {
    return [...this.heap].sort((left, right) => compareUpcomingKeys(left.key, right.key)).map(entry => entry.record);
  }
}
