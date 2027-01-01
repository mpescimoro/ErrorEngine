# IBM i (AS/400)

ErrorEngine reads IBM i through JT400 (JTOpen), the open-source driver of IBM. It needs no license and nothing installed on the IBM i, which can be any version from 7.3 on.

The driver is written in Java, so ErrorEngine needs two things that do not come with it: Java, and the file of the driver.

## 1. Install Java

Install it on the computer that runs ErrorEngine. Any Java from version 11 on works. A JRE, which only runs programs, is enough. A JDK, made for programmers, works too.

| On | Install it with |
|----|-----------------|
| Windows | `winget install EclipseAdoptium.Temurin.21.JRE` in a terminal, or the `.msi` file from [Adoptium](https://adoptium.net/temurin/releases/?version=21) (JRE, Windows x64), with its default choices |
| Debian, Ubuntu | `sudo apt install default-jre-headless` |
| Red Hat and similar | `sudo dnf install java-21-openjdk-headless` |
| macOS | `brew install --cask temurin@21` |
| Docker | See [Docker](#docker) below |

There is nothing else to set. ErrorEngine finds Java by itself, even without `JAVA_HOME` or the `Path`, and without a restart.

The Java of java.com is version 8, which is too old. If another program needs it, leave it there: ErrorEngine ignores it and uses the new one.

## 2. Download the driver

The driver is one file, `jt400.jar`, in the `lib` folder of ErrorEngine. Open a terminal in the folder of ErrorEngine. On Windows run:

```
curl.exe -f -o lib\jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar
```

On Linux and macOS run:

```bash
curl -f -o lib/jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar
```

If ErrorEngine runs as a service on Linux, with its own account, write `sudo -u errorengine` before the command. You can also open the address in a browser, and save the file in `lib` as `jt400.jar`.

## 3. Check

Open **Settings**. Under **Database connections**, among the drivers, IBM i (AS/400) must be green. If it is not, the page says what is missing.

## 4. Create the connection

Go to **DB connections** → **New connection**.

| Field | Value |
|-------|-------|
| Database type | IBM i (AS/400) |
| Host | Name or address of the IBM i |
| Library | The library of your tables, such as `MYLIB`. A query can then write `ORDERS` alone, and `OTHERLIB.ORDERS` for another library. It can be empty |
| Username, Password | A user profile of the IBM i. Choose one that can only read, if you can |

Click **Test connection**, then save. There is no port to write.

## Docker

With Docker, Java and the driver go into the image. Put `jt400.jar` in `lib` as above, and write this in `compose.override.yaml`:

```yaml
services:
  errorengine:
    build:
      args:
        PACKAGES: default-jre-headless
```

Then run `docker compose up -d`.

## If something does not work

### "Java was not found", or "The Java found is too old"

ErrorEngine looks for Java in the folders where the installers put it, such as `C:\Program Files` and `/usr/lib/jvm`, in the `Path` and in `JAVA_HOME`. If yours is somewhere else, write its folder in `.env`, the one that contains `bin`, and restart ErrorEngine:

```
ERRORENGINE_JAVA_HOME=D:\Java\jre-21
```

Use the same setting to choose among several Javas. The log says which one ErrorEngine uses: `Java 21 started for IBM i, from ...`.

### "jt400.jar not found"

The file is not in the `lib` folder of ErrorEngine, or it has another name. Windows can hide the end of a name, so what it shows as `jt400.jar` may be `jt400.jar.jar`.

### "Java did not start"

The message says why. For example, a 32-bit Java does not work with a 64-bit Python. Install the right one and restart ErrorEngine, which tries to start Java only once.

### The connection is refused, or there is no answer

JT400 talks to the host servers of the IBM i, on the ports 449, 8470, 8471 and 8476. The firewalls must let the computer of ErrorEngine reach them. If the host servers are stopped, `STRHOSTSVR SERVER(*ALL)` on the IBM i starts them.

### The user or the password is refused

Try the same ones in another program, such as a 5250 session. The user profile may be disabled, or its password may have expired. To read the tables, the profile needs authority on them and on their library.

## Large objects and binary data

CLOB, DBCLOB, NCLOB and XML columns are read as text.

Binary columns, such as BLOB, BINARY or CHAR FOR BIT DATA (CCSID 65535), show as `<binary>` and cannot be key fields. If such a column holds text, convert it in the query: `CAST(CODE AS CHAR(10) CCSID 37)` with the CCSID of the text, or `HEX(CODE)`.

## Why Java?

The alternatives ask for more. `ibm_db`, which is the type **AS/400 (DB2)** of ErrorEngine, needs a DB2 Connect license. `pyodbc` needs the ODBC driver of IBM installed on the computer. JT400 is a single free file.
