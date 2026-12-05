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

def make(text, **kw):
    v=Gtk.TextView(); v.get_buffer().set_text(text); e=VimEngine(v, **kw)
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

# -- 第一批：操作符、文本对象、重复、Visual、命令行、搜索 ----------
def type_insert(v, text):
    b=v.get_buffer(); b.insert(b.get_iter_at_mark(b.get_insert()), text)

v,e=make("one two three"); keys(e,"d","2","w"); assert text(v)=="three", text(v)
v,e=make("a b c d e f"); keys(e,"2","d","3","w"); assert text(v)=="f", text(v)
v,e=make("1\n2\n3\n4"); keys(e,"2","d","d"); assert text(v)=="3\n4", text(v)
v,e=make("1\n2\n3"); keys(e,"2","y","y","G","p"); assert text(v)=="1\n2\n3\n1\n2\n", text(v)
v,e=make("one two"); keys(e,"d","i","w"); assert text(v)==" two", text(v)
v,e=make("one two"); keys(e,"c","i","w"); type_insert(v,"X"); keys(e,"Escape","w","."); assert text(v)=="X X", text(v)
v,e=make("abc"); keys(e,"i"); b=e.buffer; b.insert(b.get_iter_at_mark(b.get_insert()),"X"); keys(e,"Escape","l","."); assert text(v)=="XXabc", text(v)
v,e=make("one two"); keys(e,"c","a","w"); type_insert(v,"X"); keys(e,"Escape"); assert text(v)=="Xtwo", text(v)
v,e=make("abc\ndef"); keys(e,"c","c"); type_insert(v,"X"); keys(e,"Escape","j","."); assert text(v)=="X\nX", text(v)
v,e=make("abcdef"); keys(e,"x","."); assert text(v)=="cdef", text(v)
v,e=make("abcxdef"); keys(e,"d","f","x"); assert text(v)=="def", text(v)
v,e=make("abcxdef"); keys(e,"d","t","x"); assert text(v)=="xdef", text(v)
v,e=make("a,b,c"); e._set_cursor(0,4); keys(e,"F",","); assert e.cursor()==(0,3)
keys(e,";"); assert e.cursor()==(0,1)
v,e=make("a\nb\nc\nd"); keys(e,"3","G"); assert e.cursor()==(2,0)
keys(e,"2","g","g"); assert e.cursor()==(1,0)
v,e=make("a\nb\nc"); e._set_cursor(2,0); keys(e,"d","g","g"); assert text(v)=="", repr(text(v))
v,e=make("abcdef"); e._set_cursor(0,2); keys(e,"D"); assert text(v)=="ab"
v,e=make("abcdef"); e._set_cursor(0,2); keys(e,"C"); type_insert(v,"X"); keys(e,"Escape"); assert text(v)=="abX"
v,e=make("a\nb"); keys(e,"Y","G","p"); assert text(v)=="a\nb\na\n"
v,e=make("abc"); e._set_cursor(0,1); keys(e,"s"); type_insert(v,"X"); keys(e,"Escape"); assert text(v)=="aXc"

v,e=make("a\nb"); keys(e,"V","j",">"); assert text(v)=="    a\n    b", text(v)
keys(e,"u")
v,e=make("    a\n    b"); keys(e,"V","j","<"); assert text(v)=="a\nb", text(v)
v,e=make("abc"); keys(e,"v","l","~"); assert text(v)=="ABc"
v,e=make("abcdef"); keys(e,"v","l","l","r","X"); assert text(v)=="XXXdef"
v,e=make("abcdef"); keys(e,"v","l","Escape","g","v","d"); assert text(v)=="cdef"
v,e=make("a\nb\nc"); keys(e,"V","j","J"); assert text(v)=="a b\nc"
v,e=make("abcd"); keys(e,"v","l","o","d"); assert text(v)=="cd"
v,e=make("abcdef"); keys(e,"R"); e.handle_key("X"); e.handle_key("Y"); keys(e,"Escape"); assert text(v)=="XYcdef"

v,e=make("foo bar foo"); keys(e,"*"); assert e.cursor()==(0,8)
v,e=make("foo foobar"); keys(e,"g","*"); assert e.cursor()==(0,4)
v,e=make("foo bar foo"); e._set_cursor(0,8); keys(e,"#"); assert e.cursor()==(0,0)

v,e=make("foo bar foo"); keys(e,"/","f","o","o","Return"); tag=e.buffer.get_tag_table().lookup("vim-search")
def tagged():
    count=0; it=e.buffer.get_start_iter()
    while True:
        if tag and it.has_tag(tag): count+=1
        nxt=it.copy()
        if not nxt.forward_char(): break
        it=nxt
    return count
assert tagged()>0
keys(e,":","n","o","h","Return"); assert tagged()==0

calls=[]
v,e=make("abc", on_save=lambda: calls.append("w"), on_quit=lambda: calls.append("q"), on_force_quit=lambda: calls.append("q!"), on_reload=lambda force: calls.append(("e",force)))
keys(e,":","w","q","Return"); assert calls==["w","q"], calls
keys(e,":","q","!","Return"); assert calls[-1]=="q!", calls
keys(e,":","e","Return"); keys(e,":","e","!","Return"); assert calls[-2:]==[("e",False),("e",True)], calls

v,e=make("a\nb\nc\nd"); e._set_cursor(0,0); keys(e,":","3","Return"); assert e.cursor()==(2,0), e.cursor()
keys(e,":","0","Return"); assert e.cursor()==(0,0), e.cursor()
v,e=make("abc"); keys(e,":","1","Return"); e.handle_key(":"); e.handle_key("Up"); assert e.command_text=="1"
e.handle_key("Down"); assert e.command_text==""
v,e=make("foo bar foo"); keys(e,"/","f","o","o","Return"); e.handle_key("/"); e.handle_key("Up"); assert e.command_text=="foo"
print("vim batch ok")
