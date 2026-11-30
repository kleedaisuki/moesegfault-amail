import { WorkerEntrypoint } from "cloudflare:workers";
import { queueJson } from "./queue-json";
import { decodeTraceRecord } from "./trace-record";

export default class TraceSink extends WorkerEntrypoint {
  queue(batch: MessageBatch): void {
    for (const message of batch.messages) {
      let record;
      try {
        record = decodeTraceRecord(queueJson(message.body));
      } catch {
        // A structured-clone-only payload cannot be a Mail or Role JSON record.
      }
      if (record === undefined) {
        message.ack();
        continue;
      }
      try {
        console.log(JSON.stringify(record));
        message.ack();
      } catch {
        message.retry();
      }
    }
  }
}
