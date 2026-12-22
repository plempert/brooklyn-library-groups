# Brooklyn library groups

Brooklyn Public Library lists every event date separately. This turns each recurring series, such as a weekly chess class or a monthly book club, into one group you can open to see when and where it meets.

This is an unofficial project and isn't connected to the library. Check the library's page before you go.

## Demo and full version

- **[The demo](https://plempert.github.io/brooklyn-library-groups/)** (the `docs` folder) shows every branch with events coming up, saved on one day. It never updates.
- **The full version** runs on your computer. It downloads current events and checks the library again when you open a group.

## Run it yourself

Download the code with `git clone https://github.com/plempert/brooklyn-library-groups.git`, then run these inside that folder.

You need Python 3.9 or later. There is nothing else to install.

1. Find your branch's ID. The first time takes about 3 minutes.

   ```bash
   python3 bpl_sync.py --list
   ```

2. Download that branch's events. 10130 is Sheepshead Bay. Most branches take a few minutes.

   ```bash
   python3 bpl_sync.py --branches 10130
   ```

3. Start the site, then open http://localhost:8000.

   ```bash
   python3 app.py
   ```

Run step 2 again whenever you want new groups to appear. To get every branch, run `python3 bpl_sync.py` on its own, which takes a few hours the first time.

The library asks for 30 seconds between automated requests, which is why downloads are slow. Please don't shorten the gap.

## Follow a group

Press **Follow** on a group's page to keep it at the top of the home page. Follows are saved in your browser, so they don't carry over to other devices, and clearing your browser data removes them. If a group's next date is cancelled, its card says so.

## Make your own demo

```bash
python3 export_demo.py --branches 10130,10056
```

Use `--branches all` for every branch.

This writes plain files to `docs`, which GitHub Pages can serve.

## More

[DESIGN.md](DESIGN.md) explains the library's data, how events are grouped, and known limits. Run the tests with `python3 -m unittest`.
