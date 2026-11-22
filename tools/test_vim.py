import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["GI_TYPELIB_PATH"] = str(ROOT / "category_app" / "vendor" / "girepository-1.0")
import gi
gi.require_version("Gtk","4.0"); gi.require_version("GtkSource","5")
from gi.repository import Gtk
Gtk.init()
from category_app.vim import VimEngine, NORMAL, INSERT, VISUAL

def make(text):
    v=Gtk.TextView(); v.get_buffer().set_text(text); e=VimEngine(v)
    e._set_cursor(0,0); return v,e
def keys(e,*seq):
    for k in seq:
        e.handle_key(k)
def text(v): return v.get_buffer().get_text(v.get_buffer().get_start_iter(),v.get_buffer().get_end_iter(),True)

v,e=make("one two\nthree four")
keys(e,"l","l"); assert e.cursor()==(0,2), e.cursor()
keys(e,"w"); assert e.cursor()==(0,4), e.cursor()
keys(e,"b"); assert e.cursor()==(0,0), e.cursor()
keys(e,"$"); assert e.cursor()==(0,7), e.cursor()
keys(e,"g","g"); assert e.cursor()==(0,0)
keys(e,"G"); assert e.cursor()==(1,0)
# insert i
e._set_cursor(0,0)
keys(e,"i"); assert e.mode==INSERT
b=v.get_buffer(); b.insert(b.get_iter_at_mark(b.get_insert()),"X")
keys(e,"Escape"); assert e.mode==NORMAL and text(v).startswith("Xone")
# dd / p
v,e=make("a\nb\nc"); e._set_cursor(0,0); keys(e,"d","d"); assert text(v)=="b\nc", text(v)
keys(e,"p"); assert text(v)=="b\na\nc", text(v)
# visual line delete
v,e=make("a\nb\nc"); e._set_cursor(0,0); keys(e,"V","j","d"); assert text(v)=="c", text(v)
# search and n
v,e=make("foo bar foo"); e._set_cursor(0,0); keys(e,"/","f","o","o","Return"); assert e.cursor()==(0,8), e.cursor()
keys(e,"n"); assert e.cursor()==(0,0), e.cursor()
# range delete
v,e=make("1\n2\n3\n4"); e._set_cursor(2,0); keys(e,":","1",",","2","d","Return"); assert text(v)=="3\n4", text(v)
# substitute
v,e=make("aa aa\nbb"); e._set_cursor(0,0); keys(e,":","1","s","/","a","a","/","A","A","/","g","Return"); assert text(v)=="AA AA\nbb", text(v)
# undo
keys(e,"u"); print("after undo", repr(text(v)))
print("vim ok")
# pattern ranges and %/.,$ commands
v,e=make("a1\nb2\nc3\nd4"); e._set_cursor(0,0); keys(e,":","%","d","Return"); assert text(v)=="", repr(text(v))
v,e=make("a1\nb2\nc3\nd4"); e._set_cursor(1,0); keys(e,":",".",",","$","d","Return"); assert text(v)=="a1\n", repr(text(v))
v,e=make("aa\nbb\naa"); e._set_cursor(0,0); keys(e,":","/","b","b","/","d","Return"); assert text(v)=="aa\naa", repr(text(v))
# range yank
v,e=make("1\n2\n3\n4"); e._set_cursor(0,0); keys(e,":","1",",","2","y","Return"); keys(e,"G","p"); assert text(v).endswith("4\n1\n2\n"), repr(text(v))
# backward search and star
v,e=make("foo bar foo"); e._set_cursor(0,8); keys(e,"?","f","o","o","Return"); assert e.cursor()==(0,0), e.cursor()
v,e=make("foo bar foo"); e._set_cursor(0,0); keys(e,"*"); assert e.cursor()==(0,8), e.cursor()
