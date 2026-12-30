"""How long the servers of Flow keep an idle connection open.

uvicorn closes an idle connection after 5 seconds by default; httpx, the
client of every Flow service and of the provider SDK, stops reusing one after
5 seconds as well. A call that starts in that moment goes out on a connection
the server is just closing and fails (issue #264). Servers therefore keep idle
connections clearly longer than their clients, so a client always gives one up
before the server does.
"""

KEEP_ALIVE_SECONDS = 15
