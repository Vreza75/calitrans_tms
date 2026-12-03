import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { AuthProvider, useAuth } from "@/lib/auth/AuthContext";
import { QueryProvider } from "@/lib/query/QueryProvider";
import { DispatchCard } from "@/components/dispatch/DispatchCard";
import type { LoadListItem } from "@/lib/api/types";

it("old assignment 401 cannot redirect a newer accounting session or trigger protected queries", async () => {
  const key = "calitrans_web_session_token";
  sessionStorage.setItem(key,"dispatcher");
  let returnHistory!: (response: Response) => void;
  const history = new Promise<Response>((resolve) => { returnHistory = resolve; });
  const fetchMock = vi.spyOn(globalThis,"fetch").mockImplementation(async(input,init) => {
    const path = new URL(String(input)).pathname;
    const role = new Headers(init?.headers).get("Authorization");
    if (path.endsWith("/me")) return Response.json({owner_operator_features_enabled:true,
      permissions:role === "Bearer dispatcher" ? ["dispatch:transition"] : []});
    if (path.endsWith("/login")) return Response.json({token:"accounting"});
    if (path.endsWith("/assignments")) return history;
    if (path.endsWith("/active")) return Response.json([]);
    throw new Error(path);
  });
  function Screen() {
    const auth = useAuth();
    return <>
      <button onClick={()=>void auth.signIn("synthetic@test.example","test")}>Switch Role</button>
      {auth.isAuthenticated && <ul><DispatchCard load={{id:42,status:"Ready to Dispatch"} as LoadListItem}/></ul>}
    </>;
  }
  render(<QueryProvider><AuthProvider><Screen/></AuthProvider></QueryProvider>);
  fireEvent.click(await screen.findByRole("button",{name:"Assign"}));
  await waitFor(()=>expect(fetchMock.mock.calls.some(([url])=>String(url).endsWith("/assignments"))).toBe(true));
  await act(async()=> fireEvent.click(screen.getByRole("button",{name:"Switch Role"})));
  await act(async()=>returnHistory(Response.json({}, {status:401})));
  expect(sessionStorage.getItem(key)).toBe("accounting");
  expect(screen.queryByRole("button",{name:"Assign"})).not.toBeInTheDocument();
  expect(fetchMock.mock.calls.filter(([url])=>String(url).endsWith("/assignments"))).toHaveLength(1);
  fetchMock.mockRestore();
});
