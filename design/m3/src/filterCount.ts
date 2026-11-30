// Count of the last 20 mails that would start the flow with a trigger setting.

import { mailVerdict } from "./filter";
import { SAMPLE_MAILS } from "./mails";
import type { Config } from "./types";

export const startCount = (c: Config): number => SAMPLE_MAILS.filter((m) => mailVerdict(c, m).ok).length;
