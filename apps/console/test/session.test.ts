import { describe, expect, it, vi } from "vitest";
import { readSession, signInAddress } from "../src/session";

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("readSession", () => {
  it("names the signed-in person", async () => {
    const fetcher = vi.fn(async () => answer(200, { name: "Anna Albrecht", user: "anna", roles: ["flow-member", 7], csrf: "c-1", contact: "IT-Service" }));
    // The contact says whom to ask to unlock a template (#66 study).
    expect(await readSession(fetcher)).toEqual({ kind: "signed-in", name: "Anna Albrecht", user: "anna", roles: ["flow-member"], csrf: "c-1", contact: "IT-Service" });
    expect(fetcher).toHaveBeenCalledWith("/auth/session", expect.objectContaining({ credentials: "same-origin" }));
  });

  it("knows a person without access, with and without a contact", async () => {
    const body = { code: "FLOW-API-FORBIDDEN", name: "Carla Conrad", contact: "IT", correlation_id: "k-1", csrf: "c" };
    expect(await readSession(async () => answer(403, body))).toEqual({
      kind: "no-access",
      name: "Carla Conrad",
      contact: "IT",
      reference: "k-1",
      csrf: "c",
    });
    const bare = await readSession(async () => answer(403, { ...body, contact: null, correlation_id: undefined }));
    expect(bare).toMatchObject({ kind: "no-access", contact: null, reference: "" });
  });

  it("sends a person without a session to the sign-in", async () => {
    expect(await readSession(async () => answer(401, {}))).toEqual({ kind: "signed-out" });
  });

  it("reports an unreachable or confused server", async () => {
    expect(await readSession(async () => Promise.reject(new Error("down")))).toEqual({ kind: "unreachable" });
    expect(await readSession(async () => answer(502, {}))).toEqual({ kind: "unreachable" });
    expect(await readSession(async () => new Response("<html>", { status: 200 }))).toEqual({ kind: "unreachable" });
    expect(await readSession(async () => answer(200, { name: "", csrf: "c" }))).toEqual({ kind: "unreachable" });
    expect(await readSession(async () => answer(200, { name: "x".repeat(201), csrf: "c" }))).toEqual({ kind: "unreachable" });
  });
});

describe("signInAddress", () => {
  it("comes back to the current address", () => {
    expect(signInAddress({ pathname: "/workflows", search: "?folder=a" } as Location)).toBe(
      "/auth/login?return_to=%2Fworkflows%3Ffolder%3Da",
    );
  });
});
