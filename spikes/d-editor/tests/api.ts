export const API = "http://127.0.0.1:56401";

export interface Compare {
  digest_original: string;
  digest_saved: string;
  comments: {
    count_original: number;
    count_saved: number;
    lost: [string, string][];
    added: [string, string][];
    equal: boolean;
  };
}

export async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(API + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path}: ${res.status} ${await res.text()}`);
  return (await res.json()) as T;
}

export const compare = (original: string, saved: string) =>
  post<Compare>("/compare", { original, saved });
export const digest = async (text: string) => (await post<{ digest: string }>("/digest", { text })).digest;
export const comments = async (text: string) =>
  (await post<{ comments: [string, string][] }>("/comments", { text })).comments;
